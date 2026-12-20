#!/usr/bin/env python3
"""电商美工. Setup, credential onboarding, desktop and batch cutout."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

import artwork as art
from credentials import authorize, configured
from picwish_api import Issue, Client, api_key, points, decimal_text
from runtime import home, desktop, setup_engine, inspect, SCRIPTS, node_path, child_env

FORMATS = {".jpg", ".jpeg", ".png", ".webp"}
OTHER_IMAGES = {
    ".heic",
    ".heif",
    ".bmp",
    ".tif",
    ".tiff",
    ".svg",
    ".avif",
    ".gif",
    ".jfif",
    ".psd",
    ".raw",
}
USAGE = "请指定一张图片、上传附件，或告诉我桌面的文件名或文件夹名。只有在范围明确后才处理。"
LIMIT = "普通无描边抠图每张预计 0.5 算粒。同一底稿换尺寸和导出白底、透明版在本地完成。"


def single_file():
    return home() / "preferences" / "ordinary-object.json"


def single_scope(key):
    # Bind a grant to the exact service, credential, operation and cost.
    # Never export this private record or infer a grant just from having a key.
    from picwish_api import HOST

    endpoint, half, _, _, params = art.ROUTES["cutout"]
    return {
        "version": 1,
        "host": HOST,
        "endpoint": endpoint,
        "parameters": params,
        "key_ref": art.digest(["one-object", key]),
        "half_credits": half,
    }


def permitted(key):
    location = single_file()
    if not location.is_file() or location.is_symlink():
        return False
    try:
        grant = json.loads(art.read_small(location, 4096))
    except (ValueError, OSError, Issue):
        return False
    return art.ROUTES["cutout"][1] == 1 and grant == single_scope(key)


def preference(args):
    target = single_file()
    if args.require_quote:
        target.unlink(missing_ok=True)
        enabled = False
    else:
        if art.ROUTES["cutout"][1] != 1:
            raise Issue("普通抠图价格已变化，请重新核对授权。")
        key = api_key()
        art.save(target, single_scope(key))
        enabled = permitted(key)
    return {
        "single_authorized": enabled,
        "single_limit": "0.5" if enabled else "0",
        "batch_requires_quote": True,
        "network": False,
        "images_sent": 0,
        "new_credits": "0",
    }


class Choice(Issue):
    def __init__(self, message, choices=()):
        super().__init__(message)
        self.choices = list(choices)


def norm(s):
    return unicodedata.normalize("NFC", str(s)).casefold()


def link(p):
    return (
        p.is_symlink()
        or getattr(p, "is_junction", lambda: False)()
        or (os.name == "nt" and bool(getattr(p.lstat(), "st_file_attributes", 0) & 0x400))
    )


def pick(name, want_dir=False):
    name = name.strip()
    if not name or name.startswith(".") or any(c in name for c in "/\\:*?[]\0"):
        raise Choice("请给出桌面上某一个文件或文件夹的名称。子目录用完整路径。")
    root = desktop()
    if not root.is_dir():
        raise Choice("当前 Agent 读不到你的桌面。请提供附件或它可以访问的文件路径。")
    pool = []
    for p in root.iterdir():
        if p.name.startswith(".") or link(p):
            continue
        if p.is_dir() if want_dir else p.is_file() and p.suffix.lower() in FORMATS | OTHER_IMAGES:
            pool.append(p)
    key = norm(name)
    exact = [p for p in pool if norm(p.name) == key]
    candidates = exact or [p for p in pool if not want_dir and norm(p.stem) == key]
    if len(candidates) == 1:
        return candidates[0]
    suggestions = candidates or [p for p in pool if key in norm(p.name)]
    raise Choice(
        "未找到明确匹配。请指定准确的文件名或文件夹名。", sorted(p.name for p in suggestions)[:12]
    )


def clean_stem(name):
    s = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", unicodedata.normalize("NFC", name))
    s = s.strip(" .")
    if not s or re.match(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])($|\.)", s, re.I):
        s = "商品-" + s
    return s.encode("utf-8")[:135].decode("utf-8", "ignore").rstrip(" .")


def gather(args, work=None):
    work = (work or args.work or home() / "workspace").resolve()
    scope = None
    skipped = []
    if args.input:
        inputs = [Path(x).expanduser() for x in args.input]
    elif args.desktop:
        inputs = [pick(args.desktop)]
    elif args.folder or args.desktop_folder:
        root = pick(args.desktop_folder, True) if args.desktop_folder else Path(args.folder).expanduser()
        if not root.is_dir() or link(root):
            raise Choice("请选择存在的普通文件夹。")
        scope = root.resolve()
        if work == scope or work in scope.parents or home() in scope.parents:
            raise Choice("不能把私有任务目录当作商品文件夹。请指定原图目录。")
        if scope in {Path.home().resolve(), desktop().resolve(), Path(scope.anchor), home().resolve()}:
            raise Choice("请只选择要处理的图片或指定的商品子文件夹。")
        inputs = []
        for directory, subdirs, names in os.walk(
            scope,
            followlinks=False,
            onerror=lambda e: (_ for _ in ()).throw(Issue("文件夹读取失败，未开始上传。")),
        ):
            d = Path(directory)
            if (
                (d / "校样" / "plan.json").is_file()
                or d.resolve() in {home().resolve(), work}
                or (d / ".picwish.lock").exists()
                or ((d / "plans").is_dir() and (d / "jobs").is_dir())
            ):
                subdirs[:] = []
                if d == scope:
                    raise Choice("这是已生成的结果目录。需要换尺寸时选择其中的原尺寸透明稿。")
                continue
            subdirs[:] = sorted(
                n for n in subdirs if args.recursive and not n.startswith(".") and not link(d / n)
            )
            for name in sorted(names):
                p = d / name
                if name.startswith(".") or p.suffix.lower() not in FORMATS | OTHER_IMAGES:
                    continue
                if link(p) or not p.is_file():
                    skipped.append({"name": str(p.relative_to(scope)), "reason": "跳过链接或特殊文件"})
                else:
                    inputs.append(p)
    else:
        raise Choice(USAGE)
    if not inputs:
        raise Choice("没有找到可处理的图片。文件夹默认只读第一层。")
    if args.recursive and scope is None:
        raise Issue("只有指定文件夹时才能包含子目录。")
    for p in inputs:
        if not p.is_file() or link(p):
            raise Choice("原图未找到或是链接。请给出可读取的实际文件路径。")
    return [p.resolve() for p in inputs], scope, skipped


def target_for(args, files, scope):
    if args.out:
        target = Path(args.out).expanduser()
        if target.exists() or target.is_symlink():
            raise Issue("目标已存在，请指定一个新的输出文件夹。不会覆盖原图。")
        target = target.resolve()
    else:
        first = scope or files[0]
        stem = clean_stem(scope.name if scope else first.stem if len(files) == 1 else "批量")
        base = first.parent / (stem + "-抠图结果")
        target = base
        i = 1
        while target.exists() or target.is_symlink():
            i += 1
            target = base.with_name(base.name + "-" + str(i))
    if scope and (scope == target or scope in target.parents):
        raise Issue("结果目录需在输入文件夹外，避免下次批跑重新读入。")
    if target == home() or home() in target.parents or target in home().parents:
        raise Issue("不要把商品交付目录与私有运行目录混用。")
    return target


def check_options(args):
    sizes = args.sizes.split(",")
    if (
        not 1 <= len(sizes) <= 8
        or not all(re.fullmatch(r"[0-9]{3,4}", n) and 256 <= int(n) <= 4096 for n in sizes)
        or len(set(map(int, sizes))) != len(sizes)
    ):
        raise Issue("输出尺寸填 256 到 4096 之间的整数，多个尺寸用逗号分隔。")
    args.sizes = ",".join(str(int(x)) for x in sizes)
    if args.angle is not None and (not math.isfinite(args.angle) or abs(args.angle) > 180):
        raise Issue("旋转角度必须在 -180 和 180 之间。")
    if args.expect and not re.fullmatch("[0-9a-f]{64}", args.expect):
        raise Issue("请使用该批报价的完整确认码。")


def normalized(p, sha, work):
    dest = work / "normalized"
    loc = dest / (sha + ".json")
    if loc.exists():
        name = json.loads(loc.read_bytes())["file"]
    else:
        r = subprocess.run(
            [node_path(), str(SCRIPTS / "normalize.cjs"), str(p), sha, str(dest)],
            env=child_env(),
            capture_output=True,
            timeout=90,
        )
        if r.returncode:
            raise Issue("不能安全校正这张图的方向或元数据，保留原件。")
        name = r.stdout.decode("ascii").strip()
    if not re.fullmatch("[a-f0-9]{64}[.]png", name):
        raise Issue("标准化副本索引异常。")
    data = art.read_small(dest / name, 50000000)
    if art.sha(data) != name[:-4]:
        raise Issue("工作副本已变化，请检查本地文件。")
    if not loc.exists():
        art.save(loc, {"file": name})
    return dest / name, data


def binding(work, raw_hash):
    return work / "reviewed" / raw_hash / "source.json"


def approved(work, raw_hash):
    location = binding(work, raw_hash)
    if not location.exists():
        return None
    v = json.loads(location.read_bytes())
    master = location.with_name("master.png")
    if (
        v["source_sha256"] != raw_hash
        or not math.isfinite(v["angle"])
        or abs(v["angle"]) > 180
        or art.sha(art.read_small(master, 50000000)) != v["sha256"]
    ):
        raise Issue("已有精修底稿与原片记录不一致，暂停以避免重复提交。")
    return master, v["angle"]


def remember(args, work):
    if not args.reviewed:
        raise Issue("仅登记已对照原图、确认属于同一商品并且同坐标的透明稿。")
    source, master = args.input.resolve(), args.master.resolve()
    raw = art.read_small(source, 50000000)
    info = art.probe(raw)
    recipe = art.recipe(master, "local")["input"]
    if (
        recipe["ext"] != "png"
        or (recipe["width"], recipe["height"]) != (info["width"], info["height"])
        or not math.isfinite(args.angle)
        or abs(args.angle) > 180
    ):
        raise Issue("底稿应为与原片相同尺寸、方向一致的透明 PNG。")
    target = binding(work, info["sha256"])
    entry = {"source_sha256": info["sha256"], "sha256": recipe["sha256"], "angle": args.angle}
    if target.exists():
        if json.loads(target.read_bytes()) != entry:
            raise Issue("已有不同的复核版本，未覆盖。可直接用新透明稿出图。")
    else:
        data = art.read_small(master, 50000000)
        if art.sha(data) != entry["sha256"]:
            raise Issue("底稿在登记时变化。")
        art.atomic(target.with_name("master.png"), data)
        art.save(target, entry)
    approved(work, info["sha256"])
    return {"reviewed": entry, "network": False, "new_credits": "0"}


def prepare(p, work, args):
    raw = art.read_small(p, 50000000)
    digest = art.sha(raw)
    if not args.person:
        hit = approved(work, digest)
        if hit:
            return hit[0], "local", digest, hit[1], "reviewed"
    meta = inspect(raw, True)
    if meta["uniform"]:
        raise Issue("整张图片颜色相同，未发现可分离主体，已跳过。")
    if meta["width"] * meta["height"] > 36000000:
        raise Issue("图片像素过多，先制作可用的工作副本。")
    if meta["privateMeta"] or meta["orientation"] != 1 or meta["mode"] == "CMYK":
        p, raw = normalized(p, digest, work)
        meta = inspect(raw)
    if meta["low"] == 0 and meta["high"] >= 128 and meta["clearBorder"]:
        if meta["clearBorder"] < 4 or meta["clearPixels"] < max(
            4, meta["width"] * meta["height"] * 0.003
        ):
            raise Issue("仅有少量透明像素，不能判定已抠图。请检查原图。")
        return p, "local", digest, 0, "alpha"
    if meta["low"] != 255:
        raise Issue("透明度不明确，请检查现有底稿。")
    if max(meta["width"], meta["height"]) > 4096 or len(raw) > 10000000:
        raise Issue("超过简易入口的 4096 像素或 10 MB 限制，请另存工作副本。")
    return (
        p,
        ("person" if args.person else "cutout"),
        digest,
        0,
        ("white-check" if meta["borderWhite"] else "photo"),
    )


def stage(args, work, files, scope, excluded):
    records, sources, excluded = [], [], list(excluded)
    for p in files:
        label = str(p.relative_to(scope)) if scope else p.name
        if p.suffix.lower() not in FORMATS:
            excluded.append({"name": label, "reason": "请另存为单帧 JPG、PNG 或 WebP"})
            continue
        try:
            item, route, sha, angle, kind = prepare(p, work, args)
        except (Issue, OSError) as exc:
            excluded.append(
                {"name": label, "reason": str(exc) if isinstance(exc, Issue) else "文件不可读"}
            )
            continue
        sources.append({"path": str(p), "name": label, "sha": sha, "angle": angle, "kind": kind})
        records.append((item, route, None, "", ""))
    if not records:
        raise Choice("所选图片均需要检查，未上传。", excluded[:16])
    q = art.quote_rows(records, work)
    check = art.digest([q["plan"], sources, excluded])
    kinds = {}
    for s in sources:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    q.update(
        expect=check,
        by_kind=kinds,
        excluded=len(excluded),
        examples=excluded[:8],
        notice=LIMIT,
        upload_to="techsz.aoscdn.com" if points(q["new_credits"]) else None,
    )
    return q, sources, excluded


def render(work, q, sources, excluded, args, out):
    rows, items = art.render_inputs(work, q["plan"])
    labels, names = [], set()
    for row, source in zip(rows, sources):
        item = items[row["key"]]
        if "label" not in item:
            base = clean_stem(Path(source["name"]).stem)
            name = base
            suffix = 1
            while norm(name) in names:
                suffix += 1
                name = base + "-" + str(suffix)
            names.add(norm(name))
            item["label"] = name
            item["angle"] = source["angle"] if args.angle is None else args.angle
        labels.append({**row, "source": source["name"]})
    payload = {
        "plan": q["plan"],
        "rows": labels,
        "jobs": items,
        "destination": str(out),
        "sizes": args.sizes,
        "jpg": args.jpg,
        "proof": True,
        "friendly": True,
        "angle": args.angle,
        "contact": len(items) > 1,
        "excluded": excluded,
        "unsettled": art.hold_code(work),
    }
    result = subprocess.run(
        [node_path(), str(SCRIPTS / "batch.cjs")],
        input=json.dumps(payload).encode(),
        capture_output=True,
        env=child_env(),
    )
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise Issue("本地合成未完成。原任务和已下载结果保留。检查目标目录和磁盘空间，勿重复提交。")
    return json.loads(result.stdout)


def workflow(args, work, make_client=None):
    check_options(args)
    files, scope, excluded = gather(args, work)
    if args.angle is not None and len(files) > 1:
        raise Issue("角度只用于单张，批量图片需逐张判断。")
    q, sources, excluded = stage(args, work, files, scope, excluded)
    if args.action == "quote":
        return q
    estimate = points(q["new_credits"])
    cap = points(args.max_credits) if args.max_credits is not None else None
    if q["unsettled_plan"] and set(q["phases"]) - {"local"}:
        return {
            **q,
            "needs_recovery": True,
            "charged": None,
            "billing_hold": q["unsettled_plan"],
            "next": "上一批费用未核清。先用原计划号恢复，禁止重提。",
        }
    if args.expect and q["expect"] != args.expect:
        raise Issue("清单、原片、任务状态或报价已变化，请重新核对。")
    using_preference = False
    if (
        estimate
        and cap is None
        and len(files) == 1
        and scope is None
        and not args.person
        and not excluded
        and single_file().is_file()
        and not make_client
    ):
        auth = configured()
        if not auth["key_configured"]:
            return {**q, **auth}
        key = api_key()
        if permitted(key):
            cap = points("0.5")
            using_preference = True

            def make_client():
                return Client(key)

    if estimate and (
        cap is None or cap < estimate or ((len(files) > 1 or scope is not None) and not args.expect)
    ):
        return {
            **q,
            "needs_authorization": True,
            "next": "先核对本批上传范围及预算。批量提交还需使用本次 expect 确认码。",
        }
    if estimate and not make_client:
        auth = configured()
        if not auth["key_configured"]:
            return {**q, **auth}
    target = target_for(args, files, scope)
    for source in sources:
        if art.sha(art.read_small(Path(source["path"]), 50000000)) != source["sha"]:
            raise Issue("原图已变更，重新报价后再处理。")
    if set(q["phases"]) - {"local", "saved", "new"}:
        return {**q, "needs_recovery": True, "next": "请先查询已有任务。禁止重复提交。"}
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    if estimate:
        run = art.execute(work, q["plan"], cap=min(cap, estimate), make_client=make_client)
    else:
        run = {"network": False, "saved_this_run": 0, "errors": {}, "blocked": []}
    errors = list(run["errors"].values())
    report = {
        "plan": q["plan"],
        "requested": q["items"],
        "unique": q["unique_jobs"],
        "used_single_preference": using_preference,
        "duplicates": q["duplicate_rows"],
        "reuse": q["by_kind"].get("reviewed", 0),
        "cached": q["phases"].get("saved", 0),
        "quoted": q["new_credits"],
        "network": run["network"],
        "new_tasks_saved": run["saved_this_run"],
        "charged": None if errors or run["blocked"] else q["new_credits"],
        "billing_hold": art.hold_code(work),
        "errors": errors[:10],
    }
    if run.get("before") is not None and run.get("after") is not None:
        report["balance_change"] = decimal_text(points(run["before"]) - points(run["after"]))
    report["results"] = render(work, q, sources, excluded, args, target)
    report["input_files"] = q["items"] + len(excluded)
    if errors and not report["billing_hold"] and not run["saved_this_run"] and not run.get("groups"):
        report["status"] = "not_submitted"
        report["charged"] = "0"
        report["next"] = "未创建新任务。请检查余额或账户访问，再走原始报价。"
    elif errors or report["billing_hold"]:
        report["status"] = "needs_recovery"
        report["needs_recovery"] = True
        report["charged"] = None
    elif report["results"]["skipped"] or excluded:
        report["status"] = "partial"
    else:
        report["status"] = "ready_for_review"
    return report


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效。请看 --help。不要把密钥拼到命令行。\n")


def parser():
    root = SafeParser(description=__doc__, allow_abbrev=False)
    sub = root.add_subparsers(dest="action", required=True)
    for action in ("setup", "doctor"):
        cmd = sub.add_parser(action, allow_abbrev=False)
        mode = cmd.add_mutually_exclusive_group()
        mode.add_argument("--skip-key-check", action="store_true")
        mode.add_argument("--verify", action="store_true")
    policy = sub.add_parser(
        "policy",
        allow_abbrev=False,
        help="Remember or cancel explicit permission for one ordinary object cutout.",
    )
    choice = policy.add_mutually_exclusive_group(required=True)
    choice.add_argument("--allow-single", action="store_true")
    choice.add_argument("--require-quote", action="store_true")
    auth = sub.add_parser("auth", allow_abbrev=False)
    modes = auth.add_mutually_exclusive_group()
    modes.add_argument("--gui", action="store_true")
    modes.add_argument("--stdin", action="store_true", help="Trusted noninteractive secret pipe only")
    auth.add_argument("--replace", action="store_true")
    for action in ("quote", "cutout"):
        cmd = sub.add_parser(action, allow_abbrev=False)
        source = cmd.add_mutually_exclusive_group()
        source.add_argument("--input", nargs="+", metavar="FILE")
        source.add_argument("--desktop", metavar="NAME")
        source.add_argument("--folder", metavar="DIR")
        source.add_argument("--desktop-folder", metavar="NAME")
        cmd.add_argument("--recursive", action="store_true")
        cmd.add_argument("--person", action="store_true")
        cmd.add_argument("--sizes", default="1088,1600")
        cmd.add_argument("--angle", type=float)
        cmd.add_argument("--jpg", action="store_true")
        cmd.add_argument("--out")
        cmd.add_argument("--expect")
        cmd.add_argument("--max-credits", type=points)
        cmd.add_argument("--work", type=Path)
    cmd = sub.add_parser("remember", allow_abbrev=False)
    cmd.add_argument("--reviewed", action="store_true")
    cmd.add_argument("--input", type=Path, required=True)
    cmd.add_argument("--master", type=Path, required=True)
    cmd.add_argument("--angle", type=float, default=0)
    cmd.add_argument("--work", type=Path)
    cmd = sub.add_parser("resume", allow_abbrev=False)
    cmd.add_argument("--plan", required=True)
    cmd.add_argument("--work", type=Path)
    return root


def run(args):
    if args.action == "policy":
        return preference(args)
    if args.action == "auth":
        return authorize(args.gui, args.stdin, args.replace)
    if args.action in ("setup", "doctor"):
        result = {
            **setup_engine(args.action == "setup"),
            "python": sys.version.split()[0],
            "skill": "ecommerce-artwork",
            "display_name": "电商美工",
            "images_sent": 0,
            "new_credits": "0",
            "notice": LIMIT,
            "verified": False,
        }
        if not args.skip_key_check:
            result.update(configured())
            result["single_authorized"] = bool(
                result["key_configured"] and single_file().is_file() and permitted(api_key())
            )
            if args.verify and result["key_configured"]:
                result["balance"] = Client(api_key()).balance()["total"]
                result["verified"] = True
        return result
    setup_engine()
    work = (args.work or home() / "workspace").expanduser().resolve()
    with art.exclusive(work):
        if args.action == "remember":
            return remember(args, work)
        if args.action == "resume":
            r = art.execute(work, args.plan)
            phases = list(r.pop("states", {}).values())
            r["counts"] = {s: phases.count(s) for s in set(phases)}
            r["remaining_new"] = phases.count("new")
            if r["remaining_new"]:
                r["next"] = "仍有未提交项。恢复只查已有任务，如需继续请重新核对余量。"
            r["billing_hold"] = art.hold_code(work)
            return r
        return workflow(args, work)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        args = parser().parse_args()
        result = run(args)
        art.show(result)
        if (
            result.get("errors")
            or result.get("blocked")
            or result.get("billing_hold")
            or result.get("status") == "partial"
        ):
            return 1
        if result.get("needs_authorization") or result.get("needs_recovery"):
            return 3
        if result.get("key_configured") is False and args.action == "cutout":
            return 3
        return 0
    except Choice as e:
        art.show({"error": str(e), "choices": e.choices, "network": False})
    except Issue as e:
        art.show({"error": str(e)})
    except (
        OSError,
        ImportError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ) as e:
        art.show(
            {
                "error": "请检查本地文件、凭据存储或运行环境。已发任务请核对回执，不要重复提交。",
                "kind": type(e).__name__,
            }
        )
    return 2


if __name__ == "__main__":
    sys.exit(main())
