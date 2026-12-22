#!/usr/bin/env python3
"""电商美工。保真抠图、按需精修、本地出图与复核。明确处理直接执行，询价不上传。"""

import argparse
import importlib
import json
import os
from pathlib import Path
import sys

import arkgen
import credentials
import regions
import recognize

VERSION = "4.5.0"
NAME = "ecommerce-artwork"
BEAUTIFY_ALIASES = ("beautify", "美化", "美美化", "抠图")
LIBS = {"PIL": "Pillow>=10", "numpy": "numpy>=1.24", "scipy": "scipy>=1.10"}


ISSUES = ("brand", "uncertain-mark", "text", "tag", "external", "edge", "occluded", "overlay", "packaging")


class Once(argparse.Action):
    """Never silently replace a selected file, destination or budget on the short route."""

    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error("duplicate " + option_string)
        setattr(namespace, self.dest, values)


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效。请看 --help，密钥请用本机隐藏输入。\n")


def dependencies(*, review=False):
    missing, versions = [], {}
    for module, spec in LIBS.items():
        # Audit and zoom only decode and check existing files with Pillow.
        # Never import the rendering stack again to read a finished image.
        if review and module != "PIL":
            continue
        try:
            package = importlib.import_module(module)
            if module == "PIL":
                importlib.import_module("PIL.Image")
            if module == "scipy":
                importlib.import_module("scipy.ndimage")
            version = package.__version__
            if tuple(map(int, version.split(".")[:2])) < tuple(map(int, spec.split(">=")[1].split("."))):
                missing.append(module)
            versions[module] = version
        except (ImportError, OSError, ValueError, AttributeError):
            missing.append(module)
    return {
        "ready": not missing, "versions": versions, "missing": missing,
        "missing_packages": [LIBS[m] for m in missing],
        "install_command": [sys.executable, "-m", "pip", "install", *LIBS.values()] if missing else None,
        "next": "缺依赖，请在可用的 Python 环境补齐后重新自检。" if missing else "本机图片处理环境已就绪。",
    }


def use_installed_runtime():
    """Prefer the current Python. WorkBuddy ships a separate runtime on macOS."""
    if (sys.platform != "darwin" or sys.flags.isolated or sys.flags.no_site
            or os.environ.get("ECOMMERCE_ARTWORK_NO_FALLBACK")):
        return
    candidate = Path.home() / ".workbuddy/binaries/python/envs/default/bin/python3"
    if (not candidate.is_file() or not os.access(candidate, os.X_OK)
            or str(candidate) == sys.executable
            or dependencies(review=sys.argv[1:2] in (["audit"], ["detail"], ["review"]))["ready"]):
        return
    env = dict(os.environ, ECOMMERCE_ARTWORK_NO_FALLBACK="1")
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    os.execve(str(candidate), [str(candidate), "-B", str(Path(__file__).resolve()), *sys.argv[1:]], env)


def setup(skip=False):
    libs = dependencies()
    key, source = (None, None) if skip else arkgen.resolve_key()
    configured = None if skip else bool(key)
    unit = arkgen.estimate_cost(arkgen.DEFAULT_MODEL, 1, size=arkgen.DEFAULT_SIZE)["total_cny"]
    owner = "file" if source and source.startswith("file:") else source
    next_step = (libs["next"] if not libs["ready"] else
                 credentials.REMINDER if configured is False else "明确要求美化时用 --direct，按需上传给火山方舟并计费。只询价用 quote。")
    return {
        "skill": NAME, "display_name": "电商美工", "skill_version": VERSION,
        "python": sys.version.split()[0], "python_executable": sys.executable,
        "dependencies": libs, "ready": libs["ready"], "routes": ["local", "cutout", "refine"],
        "standards": ["clean", "preserve"], "default_standard": "clean",
        "local_cutout": False, "key_configured": configured, "verified_online": False,
        "ark_api": {"configured": configured, "key_source": owner,
                    "default_model": arkgen.DEFAULT_MODEL, "default_size": arkgen.DEFAULT_SIZE,
                    "default_unit_cny": unit, "default_concurrency": arkgen.DEFAULT_CONCURRENCY,
                    "models": [arkgen.MODELS[m]["label"] for m in arkgen.MODELS],
                    "scripts": "scripts/arkgen.py", "billed": True},
        "quote_required_before_charge": False, "quote_policy": "on_request",
        "single_image_command": "quick --direct",
        "batch_command": "inspect → cutout --brief → review → advance",
        "batch_pilot_per_group": 1, "remove_whole_labels": True,
        "default_delivery": {"sizes": [1088], "white_format": "jpg", "quality": 95},
        "direct_processing": "普通单图用 quick --direct。需要时向火山方舟发送指定图片并计费，安装和询价不上传。",
        "network": False, "images_sent": 0, "new_cost_cny": "0.00",
        "key_prompt": "skipped" if skip else "not_requested", "next": next_step,
    }


def setup_with_prompt():
    """One private local prompt, only on setup requests that allow interaction."""
    result = setup()
    if not result["ready"]:
        return result
    if result["key_configured"]:
        return {**result, "key_prompt": "already_configured"}
    if not credentials.can_prompt():
        return {**result, "key_prompt": "unavailable",
                "next": "当前没有可用的本机隐藏输入框。请使用交互终端 auth 或宿主秘密变量 ARK_API_KEY。"
                        "仍可本地预检和估价，请勿把密钥发到聊天。"}
    try:
        ark_auth(argparse.Namespace(gui=True, stdin=False, replace=False))
    except credentials.PromptCancelled:
        return {**result, "key_prompt": "cancelled",
                "next": "已取消填写。可以先做本地预检和估价，需要在线美化时再用 auth --gui 打开隐藏输入框。"}
    except (OSError, ValueError):
        return {**setup(), "key_prompt": "needs_attention",
                "next": "未能完成密钥配置，请检查本机隐藏输入框、已有配置及文件权限。"
                        "可稍后使用 auth --gui 或宿主秘密变量 ARK_API_KEY。请勿将密钥发到聊天。"}
    return {**setup(), "key_prompt": "configured"}


def ark_auth(args):
    """Save a private Ark file after an explicit local prompt. Never test with a paid POST."""
    from pictures import save_json
    if not dependencies()["ready"]:
        return setup(skip=True)
    if os.environ.get("ARK_API_KEY") or os.environ.get("ECOMMERCE_ARK_KEY_FILE"):
        raise ValueError("已有方舟环境配置，请从宿主的秘密设置管理。")
    _, source = arkgen.resolve_key()
    if source and not args.replace:
        raise ValueError("已有方舟配置。只有明确换号时才使用 --replace。")
    paths = arkgen.key_candidates()
    target = next((p for p in paths if source == "file:" + str(p)), paths[-1])
    if target.is_symlink() or target.parent.is_symlink() or (target.exists() and not args.replace):
        raise ValueError("凭据文件已存在或为链接，未覆盖。请先核实。")
    if target.exists():
        try:
            current = json.loads(target.read_text("utf8"))
            if not isinstance(current, dict) or set(current) - {"api_key", "ARK_API_KEY"}:
                raise ValueError
        except (UnicodeError, ValueError):
            raise ValueError("原文件还包含其他配置，请在原位置安全管理。") from None
    value = arkgen._valid_key(credentials.prompt(args.gui, args.stdin))
    if not value or not 8 <= len(value) <= 1024:
        raise ValueError("凭据格式无效，未写入。")
    save_json(target, {"api_key": value}, replace=args.replace)
    if arkgen.resolve_key()[0] != value:
        raise ValueError("未能确认凭据配置，请检查本地文件。")
    return {"provider": "ark", "configured": True, "verified_online": False,
            "network": False, "images_sent": 0, "new_cost_cny": "0.00"}


def parser():
    root = SafeParser(description=__doc__, allow_abbrev=False)
    commands = root.add_subparsers(dest="action", required=True)

    def action(name, help_text, aliases=()):
        cmd = commands.add_parser(name, allow_abbrev=False, help=help_text, aliases=aliases)
        cmd.set_defaults(action=name)
        return cmd

    action("version", "技能版本")
    for name in ("setup", "doctor"):
        cmd = action(name, "检查运行环境与密钥状态，默认不联网")
        checks = cmd.add_mutually_exclusive_group()
        checks.add_argument("--skip-key-check", action="store_true")
        if name == "setup":
            checks.add_argument("--prompt-key", action="store_true", help="仅缺少密钥时弹出一次本机隐藏输入框")
    cmd = action("auth", "在本机安全录入凭据")
    cmd.add_argument("--provider", choices=["ark"], default="ark")
    prompt = cmd.add_mutually_exclusive_group()
    prompt.add_argument("--gui", action="store_true")
    prompt.add_argument("--stdin", action="store_true", help="仅限宿主秘密管道")
    cmd.add_argument("--replace", action="store_true")
    action("inspect", "本地检查清单及联系表，见 inspect --help")
    action("refine", "方舟生成式精修，见 refine --help")
    action("ark", "方舟模型、估价和待核账单，见 ark --help")
    # Limit the routine attachment route to one explicit input. Multi-image,
    # marked-area, quote and reference workflows keep their separate safeguards.
    def export_format(cmd):
        fmt = cmd.add_mutually_exclusive_group()
        fmt.add_argument("--format", dest="white_format", choices=("jpg", "png", "both"), default="jpg",
                         help="白底交付格式，默认只交 JPG。png 为无损，both 两种都交。")
        fmt.add_argument("--jpg", dest="white_format", action="store_const", const="jpg",
                         help="仅交付白底 JPG，等同 --format jpg。")
        cmd.add_argument("--sizes", default="1088", help="交付方图边长，默认 1088，多个尺寸用英文逗号分隔")

    cmd = action("quick", "普通单图直接处理。仅在明确要求美化时使用，上传生成会计费。")
    cmd.add_argument("--direct", action="store_true", required=True)
    cmd.add_argument("--input", action=Once, nargs=1, required=True, metavar="FILE")
    cmd.add_argument("--out", action=Once, type=Path, required=True)
    cmd.add_argument("--issue", action="append", choices=ISSUES, default=[])
    cmd.add_argument("--max-cost-cny", action=Once)
    quantity = cmd.add_mutually_exclusive_group()
    quantity.add_argument("--pair", action="store_const", dest="count", const=2)
    quantity.add_argument("--count", action=Once, type=int)
    cmd.add_argument("--subject", help="实际售卖的商品名称与件数")
    cmd.add_argument("--keep", default="")
    cmd.add_argument("--remove")
    cmd.add_argument("--fringe")
    cmd.set_defaults(desktop=None, folder=None, desktop_folder=None, inventory=None, recursive=False,
                     view="original", standard="clean", size=arkgen.DEFAULT_SIZE, model=arkgen.DEFAULT_MODEL,
                     zones=None, reference=None, compare=False, occluded=False, extra=None, label=None,
                     transparent=False, white_only=True, white_format="jpg", originals=False, sizes="1088",
                     workers=arkgen.DEFAULT_CONCURRENCY, expect=None, confirmed=False)

    for name, hint in [("quote", "核算本次清单，不上传"), ("cutout", "方舟单图与批量做白底，明确处理用 --direct，优先本地复用"),
                       ("local", "只做本地白底、透明底稿整理和验收"),
                       ("finish", "以 -- 分隔交付参数和已完成的精修参数，按原图逐项核对")]:
        cmd = action(name, hint, BEAUTIFY_ALIASES if name == "cutout" else ())
        if name != "finish":
            data = cmd.add_mutually_exclusive_group(required=True)
            data.add_argument("--input", nargs="+", metavar="FILE")
            data.add_argument("--desktop", metavar="NAME")
            data.add_argument("--folder", metavar="DIR")
            data.add_argument("--desktop-folder", metavar="NAME")
            cmd.add_argument("--recursive", action="store_true")
            cmd.add_argument("--inventory", type=Path, help="用 inspect 生成的清单核对全部原片")
            cmd.add_argument("--occluded", action="store_true", help="外物挡住主体，需先核实原片")
            cmd.add_argument("--zones", help=regions.HELP)
            cmd.add_argument("--issue", action="append", choices=ISSUES, default=[],
                             help="看图发现的问题，可重复。不会自动发起第二个收费请求")
            cmd.add_argument("--standard", choices=["clean", "preserve"], default="clean",
                             help="默认成品零文字、零品牌标识、零挂牌，明确只去背景保留原样时用 preserve")
        if name == "local":
            cmd.add_argument("--candidate", nargs="+", type=Path, help="既有修图候选，与输入一一对应，仅本地验收")
        if name in ("cutout", "quote"):
            cmd.add_argument("--brief", type=Path, action=Once, help="与 inspect 编号绑定的商品、外物、标签和验样分组")
            cmd.add_argument("--repair-from", type=Path, action=Once, help="仅用户明确要求重做的已拒收原片，传原复核目录")
            models = cmd.add_mutually_exclusive_group()
            models.add_argument("--model", default=arkgen.DEFAULT_MODEL, help="默认使用 flash，可明确选择 5.5")
            models.add_argument("--compare", action="store_true", help="仅明确要求对比时，同一张图两个模型各生成一次")
            cmd.add_argument("--view", choices=["original", "flat-lay"], default="original",
                             help="保持原摆法。仅要求展开时用 flat-lay，须提供已核对的同款参考。")
            cmd.add_argument("--reference", type=Path,
                             help="单张原片对应的同款同色参考图。报价时单独计入上传范围。")
            cmd.add_argument("--subject", help="商品与件数，例如一只带盖杯")
            for option in ("remove", "fringe", "extra", "label"):
                cmd.add_argument("--" + option)
            cmd.add_argument("--size", default=arkgen.DEFAULT_SIZE, help="方舟生成尺寸，与本地 --sizes 分开")
            cmd.add_argument("--workers", type=int, choices=range(1, 5), default=arkgen.DEFAULT_CONCURRENCY)
        if name == "finish":
            choose = cmd.add_mutually_exclusive_group()
            choose.add_argument("--compare", action="store_true", help="两种模型对同一原片的只读对照")
            choose.add_argument("--select-model", help="仅从同图对照的回执中选择 5.5 或 flash 交付")
        export_format(cmd)
        cmd.add_argument("--out", type=Path, required=name == "finish")
        inclusion = cmd.add_mutually_exclusive_group()
        inclusion.add_argument("--originals", action="store_true", default=None, help="同时保留完整原图副本，批量默认")
        inclusion.add_argument("--no-originals", action="store_false", dest="originals", default=None,
                               help="输出成品集，不复制原图")
        media = cmd.add_mutually_exclusive_group()
        media.add_argument("--white-only", action="store_true", help="仅导出白底版本")
        media.add_argument("--transparent", action="store_true", help="必须有真实透明稿，附白底")
        count = cmd.add_mutually_exclusive_group()
        count.add_argument("--count", type=int, help="期望主体件数。只作复核提示")
        count.add_argument("--pair", action="store_const", dest="count", const=2, help="同 --count 2")
        cmd.add_argument("--keep", default="", help="在复核清单里记录必须保留的特征")
        if name == "cutout":
            cmd.add_argument("--direct", action="store_true",
                              help="已指定要处理的商品，按需上传并计费。可加 --max-cost-cny 限制本次总预算")
            cmd.add_argument("--confirmed", action="store_true")
            cmd.add_argument("--expect")
            cmd.add_argument("--max-cost-cny")
    cmd = action("remember", "绑定已复核的原尺寸透明稿")
    cmd.add_argument("--input", type=Path, required=True)
    cmd.add_argument("--master", type=Path, required=True)
    cmd.add_argument("--angle", type=float, default=0.0)
    cmd.add_argument("--standard", choices=["clean", "preserve"], default="clean")
    cmd.add_argument("--reviewed", action="store_true")
    cmd = action("combine", "按原图目录合并多条处理路线，核对每个原图位置")
    src = cmd.add_mutually_exclusive_group(required=True)
    src.add_argument("--folder")
    src.add_argument("--desktop-folder")
    cmd.set_defaults(input=None, desktop=None)
    cmd.add_argument("--recursive", action="store_true")
    cmd.add_argument("--inventory", type=Path, help="核对初始原图清单，不能中途漏图")
    cmd.add_argument("--from", dest="parts", type=Path, nargs="+", required=True)
    cmd.add_argument("--out", type=Path, required=True)
    cmd.add_argument("--no-originals", dest="originals", action="store_false")
    cmd = action("recover", "从本机历史回执找回已有候选。仅本地核验，不上传。")
    data = cmd.add_mutually_exclusive_group(required=True)
    data.add_argument("--input", nargs="+", metavar="FILE")
    data.add_argument("--folder", metavar="DIR")
    cmd.set_defaults(desktop=None, desktop_folder=None)
    cmd.add_argument("--recursive", action="store_true")
    cmd.add_argument("--out", type=Path, required=True)
    export_format(cmd)
    cmd = action("review", "分拣已有成品，逐项记录通过、待查、拒收。不提交图片。")
    cmd.add_argument("--out", type=Path, required=True, action=Once)
    cmd.add_argument("--decisions", type=Path, action=Once)
    cmd = action("batch-status", "查本机批次进度和复核文件。不启动下一轮，不上传。")
    cmd.add_argument("--batch", required=True, action=Once)
    cmd = action("advance", "核实当前批次逐项目检通过，才按原范围继续下一组。会按原计划计费。")
    cmd.add_argument("--batch", required=True, action=Once)
    cmd.add_argument("--decisions", type=Path, required=True, action=Once,
                     help="看过本轮候选后填写的 review 模板，必须对应当前阶段")
    cmd = action("detail", "留存原片与白底细节 6–8 倍对照，只用于复核")
    cmd.add_argument("--out", type=Path, required=True)
    cmd.add_argument("--id", type=int, required=True)
    cmd.add_argument("--box", required=True, help="白底成品上的像素 x,y,w,h")
    cmd.add_argument("--source-box", required=True, help="原图上对应细节的像素 x,y,w,h")
    cmd.add_argument("--size", type=int, help="默认最大规格")
    cmd.add_argument("--zoom", type=int, choices=(6, 7, 8), default=6)
    cmd = action("audit", "核对原图、每个输出和可选压缩包")
    cmd.add_argument("--out", required=True, type=Path)
    cmd.add_argument("--reviewed", action="store_true", help="只在逐图目检通过后使用")
    cmd.add_argument("--pack", type=Path, help="仅在齐套和目检通过后打包")
    cmd.add_argument("--marks", action="store_true", help="macOS 本地检查最大规格白底图上的疑似文字和条码")
    cmd.add_argument("--include-originals", action="store_true", help="用户明确需要原件压缩包时才将原图一并打包")
    return root


def run(args, parameters=()):
    if args.action == "version":
        return {"skill": NAME, "skill_version": VERSION}
    if args.action in {"setup", "doctor"}:
        if getattr(args, "prompt_key", False):
            return setup_with_prompt()
        return setup(args.skip_key_check)
    if args.action == "auth":
        return ark_auth(args)
    if not dependencies(review=args.action in ("audit", "detail", "review"))["ready"]:
        return {**setup(skip=True), "status": "dependencies_missing"}
    import workflow
    import delivery

    work = recognize.home_ok()
    if args.action == "audit":
        return delivery.audit(args.out, work, args.reviewed, args.pack, args.include_originals, args.marks)
    if args.action == "review":
        return delivery.review(args.out, work, args.decisions)
    if args.action == "batch-status":
        import batches
        return batches.status(args.batch, work)
    if args.action == "advance":
        import batches
        return batches.advance(args.batch, args.decisions, work)
    if args.action == "recover":
        import batches
        return batches.recover(args, work)
    if args.action == "detail":
        return delivery.detail(args, work)
    if args.action == "combine":
        return workflow.combine(args, work)
    if args.action == "remember":
        return workflow.remember(args, work)
    if args.action == "finish":
        return workflow.finish_generated(args, work, parameters)
    return workflow.process(args, work)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if argv[:1] == ["inspect"]:
        return recognize.main(argv[1:])
    if argv[:1] in (["refine"], ["ark"]):
        params = (["generate"] if argv[0] == "refine" else []) + argv[1:]
        if params[:1] == ["generate"] and "--help" not in params and not dependencies()["ready"]:
            print(json.dumps(setup(skip=True), ensure_ascii=False))
            return 1
        return arkgen.main(params)
    parameters = []
    if argv[:1] == ["finish"] and "--" in argv:
        split = argv.index("--")
        parameters = argv[split + 1:]
        argv = argv[:split]
    args = parser().parse_args(argv)
    try:
        if args.action == "finish" and not parameters:
            raise ValueError("请在 -- 之后附本次精修输入、提示词和目标参数。")
        result = run(args, parameters)
    except (arkgen.ArkError, ValueError) as exc:
        result = {"status": "error", "error": str(exc)}
    except (OSError, ImportError, KeyError, TypeError, RuntimeError, arkgen.sqlite3.Error):
        result = {"status": "error", "error": "检查目录、依赖与本地回执。若已提交请先核账，不要重复执行。"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("ready") is False:
        return 1
    if result.get("ok") is False or result.get("status") in {
            "error", "partial", "batch_paused", "needs_recovery", "needs_confirmation", "needs_review", "needs_key"}:
        return 2
    if args.action == "audit" and args.reviewed and not result.get("delivery_ready"):
        return 2
    if args.action == "audit" and args.pack and not result.get("zip_checked"):
        return 2
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    use_installed_runtime()
    sys.exit(main())
