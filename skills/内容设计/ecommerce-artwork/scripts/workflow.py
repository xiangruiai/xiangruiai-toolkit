"""Tie the selected sources, paid requests and review candidates to the same roster."""

from collections import Counter
import json
import math
import os
from pathlib import Path
import shutil
import time

import briefs
import delivery
import arkgen
from pictures import atomic, describe, digest, image_bytes, save_json, scan, secure_bytes, sha
import recognize
import regions


def _alternate(work):
    # Managed installations used to store reviewed masters separately.
    if os.environ.get("ECOMMERCE_ARTWORK_HOME") or work != recognize.home_ok():
        return None
    skill = Path(__file__).resolve().parents[1]
    managed = skill.parent.parent / ".runtime" / "skills" / skill.name / "workspace"
    if (skill.parent.name == "skills" and managed != work and managed.is_dir()
            and not managed.is_symlink()):
        return managed
    return None


def approved(work, raw, standard=None):
    """Only explicit, content-bound, same-size reviewed foregrounds are reusable."""
    places = [work]
    managed = _alternate(work)
    if managed:
        places.append(managed)
    for base in places:
        folder = base / "reviewed" / raw["sha256"]
        info = folder / "source.json"
        if not folder.exists():
            continue
        if folder.is_symlink() or info.is_symlink() or not info.is_file():
            raise ValueError("复核记录不完整，未发起新请求。")
        meta = json.loads(info.read_bytes())
        if standard is not None and meta.get("standard", "preserve") != standard:
            continue
        master = folder / "master.png"
        details = describe(master)
        angle = meta.get("angle")
        if (raw["sha256"] != meta.get("source_sha256") or details["sha256"] != meta.get("sha256")
                or not details["alpha"] or details["empty_alpha"]
                or (raw["width"], raw["height"]) != (details["width"], details["height"])
                or not isinstance(angle, (int, float)) or not math.isfinite(angle) or abs(angle) > 180):
            raise ValueError("已复核底稿与原片不符，暂停以免重复收费。")
        return master, angle
    return None


def remember(args, work):
    if not args.reviewed:
        raise ValueError("请先对照原图逐项检查，只登记确认无误的透明稿。")
    src = describe(args.input)
    master = describe(args.master)
    if (master["format"] != "PNG" or not master["alpha"] or master["empty_alpha"]
            or not math.isfinite(args.angle) or abs(args.angle) > 180
            or (src["width"], src["height"]) != (master["width"], master["height"])):
        raise ValueError("需要同尺寸、同坐标且主体可见的透明 PNG 与有效角度。")
    record = {"source_sha256": src["sha256"], "sha256": master["sha256"], "angle": args.angle,
              "standard": args.standard}
    dest = work / "reviewed" / src["sha256"]
    prior = approved(work, src)
    if prior:
        if sha(secure_bytes(prior[0])) != record["sha256"] or prior[1] != args.angle:
            raise ValueError("这张原图已经绑定另一版底稿，未覆盖。")
    else:
        data = secure_bytes(args.master, record["sha256"])
        dest.mkdir(mode=0o700, exist_ok=False, parents=True)
        atomic(dest / "master.png", data)
        save_json(dest / "source.json", record)
        approved(work, src)
    return {"status": "remembered", "network": False, "images_sent": 0, "new_cost_cny": "0.00"}


def sizes_for(args):
    from finalize import parse_sizes
    sizes = parse_sizes(args.sizes)
    if not sizes or len(sizes) > 8:
        raise ValueError("请指定 1 至 8 个目标尺寸。")
    return sizes


def destination(args, first, scope, private):
    if args.out:
        return delivery.reserve(args.out, scope, private)
    path = scope or Path(first)
    index = 1
    while True:
        suffix = "" if index == 1 else f"-{index}"
        base = (path.name if scope else path.stem) + "-美工结果" + suffix
        target = path.parent / base
        if not target.exists() and not target.is_symlink():
            return delivery.reserve(target, scope, private)
        index += 1


def _inventory(args, rows):
    path = getattr(args, "inventory", None)
    if path is None:
        return
    path = path.expanduser()
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("预检清单不可用。")
    data = json.loads(path.read_bytes())
    if (not isinstance(data, dict) or data.get("errors") != [] or not data.get("items")
            or path.stem != digest([data["items"], []]) or data["items"] != rows):
        raise ValueError("相对初次预检存在缺图、新增、路径或内容变动。请核对原片，未提交。")


def delivery_options(args):
    # Generation dimensions and the public image files are deliberately
    # independent. Never upload again to change the file type or square size.
    return dict(sizes=sizes_for(args), jpg=args.white_format in ("jpg", "both"),
                jpg_only=args.white_format == "jpg",
                white_only=not getattr(args, "transparent", False))


def _output_options(args, rows):
    if args.count is not None and args.count < 1:
        raise ValueError("商品件数必须为正整数。")
    include = args.originals if args.originals is not None else len(rows) > 1
    source_scope = None
    if getattr(args, "folder", None) or getattr(args, "desktop_folder", None):
        root = Path(rows[0]["path"]).parents[len(Path(rows[0]["name"]).parts) - 1]
        source_scope = {"folder": str(root), "recursive": args.recursive}
    return dict(delivery_options(args), originals=include, count=args.count, keep=args.keep,
                source_scope=source_scope)


def _space(out, rows, options):
    # Reject requests that cannot even fit the originals the user requested.
    parent = next(p for p in out.parents if p.is_dir())
    minimum = sum(r["bytes"] for r in rows) if options["originals"] else 0
    if shutil.disk_usage(parent).free <= minimum:
        raise ValueError("当前磁盘余量不足以保存选择的原图副本。")


def _open_target(out, rows, options):
    for row in rows:
        delivery.validate_source(row)
    _space(out, rows, options)
    delivery.start(out)


def _finish(rows, out, work, opts, base):
    try:
        results = delivery.build(out, rows, work, **opts)
    except (OSError, ValueError) as exc:
        return {**base, "out": str(out), "status": "partial", "delivery_ready": False,
                "error": str(exc) if isinstance(exc, ValueError) else "导出失败，请检查空间或权限。",
                "next": "保留原回执，核对后只补本地导出。"}
    return {**base, "status": "ready_for_review" if results["complete"] else "partial",
            "delivery_ready": False, "results": results,
            "next": delivery.review_next(results["detail_required"], results.get("per_item_review", False))
                    if results["complete"] else "有缺件或预筛失败，检查 issues.csv。未打包。"}


def combine(args, work):
    files, scope, excluded = recognize.gather(args, work)
    rows, errors = scan(files, scope)
    if errors or excluded:
        raise ValueError("原图目录含无法读取的项目，请先核实。未合并。")
    _inventory(args, rows)
    target = delivery.reserve(args.out, scope, work.parent)
    wanted = {row["path"]: row["sha256"] for row in rows}
    selected, sizes, jpg, white_format = {}, None, None, None
    for part in args.parts:
        part = part.expanduser().resolve()
        if part in target.parents or target in part.parents:
            raise ValueError("请将合并结果单独存放。")
        anchor, manifest = delivery.load(part, work)
        if sizes is None:
            sizes, jpg = manifest["sizes"], manifest["jpg"]
            white_format = delivery.white_format(manifest)
        if sizes != manifest["sizes"] or white_format != delivery.white_format(manifest):
            raise ValueError("各组交付规格不一致，请按相同尺寸和格式本地导出。")
        decisions = delivery.review_status(part, work, manifest)
        for source, item in zip(anchor["sources"], manifest["items"]):
            if decisions is not None and decisions[item["id"]] != "pass":
                continue
            name = source["path"]
            if wanted.get(name) != source["sha256"]:
                raise ValueError("含不属于本清单的原图或原图已被替换。")
            if item["verdict"] == "fail":
                continue  # A replacement for this original must appear in another input.
            if name in selected:
                raise ValueError("同一原图有多个候选版本，请先确定唯一版本。")
            delivery.validate_source(source)
            if not item["files"]:
                raise ValueError("有成品缺件，停止合并。")
            for record in item["files"]:
                delivery._checked_path(part, record)
            selected[name] = (part, source, item)
    if len(selected) != len(rows):
        missing = [r["name"] for r in rows if r["path"] not in selected]
        return {"status": "partial", "network": False, "new_cost_cny": "0.00", "missing": missing[:50],
                "missing_count": len(missing), "delivery_ready": False, "next": "先补齐缺件，未创建合并目录。"}
    _open_target(target, rows, {"originals": args.originals})
    summary = delivery.combined(target, rows, work, selected, sizes, jpg, args.originals,
                                {"folder": str(scope), "recursive": args.recursive},
                                jpg_only=white_format == "jpg")
    checked = delivery.audit(target, work)
    return {**checked, "results": summary, "new_cost_cny": "0.00"}


def _needs_edit(args):
    defects = {"external", "edge", "overlay", "packaging"}
    if getattr(args, "reference", None) or getattr(args, "view", "original") == "flat-lay":
        return True
    if args.standard == "clean":
        defects.update(("brand", "tag", "text"))
    return (bool(args.zones) or bool(defects.intersection(args.issue)) or getattr(args, "compare", False)
            or any(getattr(args, key, None) for key in ("remove", "label", "extra")))


def _choose(row, args, work, candidate):
    """Look for usable, intact local assets before a paid edit is even planned."""
    if row["uniform"] or row["empty_alpha"]:
        raise ValueError("图片没有可辨的主体。请核实原图。")
    row.update(standard=args.standard, declared_issues=sorted(set(args.issue)),
               view=getattr(args, "view", "original"), zones=regions.parse(args.zones),
               angle=0, alpha_required=args.transparent)
    if candidate:
        checked = describe(candidate)
        if checked["uniform"] or checked["empty_alpha"] or checked["sha256"] == row["sha256"]:
            raise ValueError("候选图为空或与原图相同。")
        if args.transparent and not checked["alpha"]:
            raise ValueError("候选图不含实际透明度，不能交付透明稿。")
        row.update(kind="external", master=checked["path"], master_sha256=checked["sha256"],
                   additional=[checked])
        return
    if not _needs_edit(args):
        prior = approved(work, row, args.standard)
        if prior:
            master, angle = prior
            row.update(kind="reviewed", master=str(master), master_sha256=sha(secure_bytes(master)), angle=angle)
            return
        if row["clear_corners"] or (args.action == "local" and row["alpha"]):
            row.update(kind="alpha", master=row["path"], master_sha256=row["sha256"])
            return
        if not args.transparent and row["flat_frame"] and not row["alpha"]:
            row.update(kind="white", master=row["path"], master_sha256=row["sha256"])
            return
        if row["alpha"] and args.action != "local":
            raise ValueError("有局部透明度但边界不清，请对照原图，避免重复生成。")
    if args.action == "local":
        raise ValueError("本地收尾只接受已有合格图、透明稿或配对候选。请先核实需精修的原片。")
    row.update(kind="refine")


def _stage(args, work):
    files, scope, excluded = recognize.gather(args, work)
    if any(work in p.parents or p == work for p in files):
        raise ValueError("源图不能来自私有回执目录。")
    rows, bad = scan(files, scope)
    errors = excluded + bad
    if errors:
        return None, {"status": "partial", "input_files": len(files) + len(excluded),
                      "skipped": len(errors), "errors": errors[:50], "network": False,
                      "next": "先核对缺失或损坏文件。未上传本批任何图片。", "images_sent": 0}
    _inventory(args, rows)
    if getattr(args, "compare", False) and len(rows) != 1:
        raise ValueError("同图对比请明确选择一张原片，两款各生成一张。")
    reference = getattr(args, "reference", None)
    if reference:
        if len(rows) != 1 or scope:
            raise ValueError("附加参考图仅用于明确选择的一张原片。整批请逐款填写计划。")
        ref = describe(reference.expanduser())
        if ref["uniform"] or ref["empty_alpha"] or ref["sha256"] == rows[0]["sha256"]:
            raise ValueError("需要同款同色的独立参考图，不能是空图或重复原片。")
        if work in Path(ref["path"]).parents:
            raise ValueError("参考图不能来自私有回执目录。")
        rows[0]["additional"] = [ref]
    candidates = getattr(args, "candidate", None)
    if candidates and (len(candidates) != len(rows) or scope):
        raise ValueError("已有修图请用 --input 和 --candidate 按相同顺序逐张配对。")
    brief = getattr(args, "brief", None)
    repairs = getattr(args, "repair_from", None)
    if brief and (args.compare or args.view != "original" or args.reference or args.subject or args.remove):
        raise ValueError("使用分组时，主体、外物直接写在 --brief 中。展开、参考和双模型对照需单独处理。")
    if repairs and (args.compare or args.standard != "clean" or args.view != "original"):
        raise ValueError("返工仅适用本次明确指定的 clean 原摆法候选，禁止自动追加对照和展开。")
    if args.action in {"cutout", "quote"} and not brief and len({r["sha256"] for r in rows}) > 1:
        sheets = recognize.sheet_bundle(files, scope, work, rows)
        return None, {"status": "needs_review", "network": False, "images_sent": 0, "requests": 0,
                      "delivery_ready": False, "new_cost_cny": "0.00", "sheets": sheets,
                      **briefs.template(work, rows),
                      "next": "批量先目检全部编号，按场景写 --brief。每组先验一张，发现残留即停止后续收费。"}
    groups = briefs.assign(brief, rows, args.standard) if brief else {}
    rejected = briefs.repairs(repairs, rows, work) if repairs else {}
    for i, row in enumerate(rows):
        options = args
        group = groups.get(row["index"])
        prior = rejected.get(row["index"])
        if group or prior:
            from copy import copy
            options = copy(args)
            if group:
                remove = group["props"] + (group["tags"] if args.standard == "clean" else [])
                options.remove = "、".join(remove)
                options.keep = "、".join(filter(None, [args.keep, group["keep"]]))
                options.subject = group["subject"]
                options.zones = ",".join(filter(None, [args.zones, group.get("zones")]))
                row.update(group=group["group"], sample=group["sample"],
                           tag_check=bool(group["tags"]) and args.standard == "clean",
                           fringe=group.get("fringe"),
                           extra=group.get("extra"))
                if row["extra"]:
                    options.extra = row["extra"]
                if ("external" in args.issue and not group["props"]) or (
                        args.standard == "clean" and "tag" in args.issue and not group["tags"]):
                    raise ValueError("所声明的外物或标签还没有列明，请把具体物件和位置写到对应分组。")
            if prior:
                if not prior["master_sha256"]:
                    raise ValueError("缺少原候选的核验记录，先恢复已有图。")
                row.update(repair_master=prior["master_sha256"], tag_check=True)
                options.subject = options.subject or prior.get("subject")
                options.remove = "、".join(filter(None, (options.remove, prior["remove"], prior["reason"])))
                options.keep = options.keep or prior["keep"]
        if options.standard == "clean" and ("tag" in options.issue or getattr(options, "label", None)):
            row["tag_check"] = True
        row.update(subject=getattr(options, "subject", None), remove=getattr(options, "remove", None),
                   keep=options.keep)
        try:
            _choose(row, options, work, candidates[i].expanduser() if candidates else None)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{row['name']} 预检失败。{exc}") from None
    return rows, destination(args, files[0], scope, work.parent)


def _plan(args, rows, target, work, opts):
    """Bind each order to the full roster including local rows, account and intended output."""
    models = arkgen.COMPARISON_MODELS if args.compare else [arkgen.norm_model(args.model)]
    if any(m not in arkgen.MODELS for m in models):
        raise ValueError("仅支持 Seedream 5.5 和 Seedream 5.0 Flash。")
    subject = args.subject or "exact product(s) shown in the source photo, with all their real accessories"
    if args.count:
        subject += f" (keep exactly {args.count} main items)"
    job = {"standard": args.standard, "size": args.size, "subject": subject,
           "view": args.view, "zones": args.zones,
           "background": "transparent" if args.transparent else "opaque"}
    for attr in ("remove", "keep", "fringe", "extra", "label"):
        if getattr(args, attr, None):
            job[attr] = getattr(args, attr)
    if "external" in args.issue and not args.remove:
        job["remove"] = "unrelated people, hands, feet, props and surroundings outside the product"
    if args.standard == "preserve":
        if "overlay" in args.issue:
            job["remove"] = (job.get("remove", "") + " All non-product promotional overlays and shadows.").strip()
        if "packaging" in args.issue:
            job["remove"] = (job.get("remove", "") + " Disposable packaging and packing bands.").strip()
    if "edge" in args.issue:
        job["extra"] = (job.get("extra", "") + " Remove stray edge remnants without trimming real parts.").strip()
    key = arkgen.resolve_key()[0]
    if key and len(key) >= 8 and key in json.dumps(job, ensure_ascii=False):
        raise ValueError("请从处理要求中移除密钥。")
    folder = work.resolve() / "requests" / digest([rows, str(target), job, opts, models, args.workers])
    plans = []
    for i, row in enumerate(rows, 1):
        if row["kind"] != "refine":
            continue
        for j, model in enumerate(models, 1):
            sources = [row["path"]] + [item["path"] for item in row.get("additional", [])]
            item = dict(job, model=model, input=sources, out=f"generated/{i:05d}-{j}.png")
            if row.get("subject"):
                item["subject"] = row["subject"] + (f" (keep exactly {args.count} main items)" if args.count else "")
            for attr in ("keep", "remove", "fringe"):
                if row.get(attr):
                    item[attr] = row[attr]
            if row.get("extra"):
                item["extra"] = " ".join(filter(None, (item.get("extra"), row["extra"])))
            item["zones"] = ",".join(row["zones"])
            plans.append(item)
    if key and len(key) >= 8 and key in json.dumps(plans, ensure_ascii=False):
        raise ValueError("请勿把凭据写入分组或图片要求。")
    blob = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in plans).encode()
    plan = folder / "plan.jsonl"
    if not plan.exists():
        try:
            atomic(plan, blob)
        except FileExistsError:
            pass
    if plan.is_symlink() or folder.resolve() != folder or plan.read_bytes() != blob:
        raise ValueError("本次计划与私有记录不符，请核实。")
    params = ["--plan", str(plan), "--meta", str(folder / "receipts.jsonl"), "--skip-existing",
              "--concurrency", str(args.workers), "--retries", "0"]
    # Keep the selected files bound to this invocation even without a quote.
    selected = [[row["sha256"], *[ref["sha256"] for ref in row.get("additional", [])]]
                for row in rows if row["kind"] == "refine" for _ in models]
    return params, (sha(blob), selected)


def _generate(params, selection, batch=None, repairs=None):
    return arkgen.cmd_generate(arkgen.build_parser().parse_args(["generate", *params]),
                               selection=selection, batch=batch, repairs=repairs)


def _attach(row, line):
    if (row["path"] != line["inputs"][0] or row["sha256"] != line["input_sha256"][0]
            or row["standard"] != line["standard"]):
        raise ValueError("精修回执与原图位置、内容或规范不一致。")
    if [item["sha256"] for item in row.get("additional", [])] != line["input_sha256"][1:]:
        raise ValueError("精修参考图与本次输入不一致。")
    row.update(master=line["output"], master_sha256=line["sha256"], model=line["model"],
               view=line["view"], zones=line["zones"],
               prompt_sha256=line["prompt_sha256"])


def process(args, work):
    """Time the script separately from any host planning or human wait."""
    start = time.monotonic()
    result = _process(args, work)
    end = time.monotonic()
    export_start = result.pop("_export_start", end)
    generation = result.pop("_generation_s", 0.0)
    result["timing_s"] = {"total": round(end - start, 3), "generation": generation,
                          "export": round(end - export_start, 3)}
    if args.action == "quick" and result.get("status") == "ready_for_review":
        # Only one file to open. Keep all evidence on disk. Never self-certify.
        summary = result["results"]
        if not summary.get("single_check"):
            return result
        return {"status": result["status"], "delivery_ready": False, "manual_review_required": True,
                "out": result["out"], "comparison": summary["comparison"],
                "sizes": result["sizes"], "white_format": summary["white_format"],
                "check": summary["single_check"], "detail_required": summary["detail_required"],
                "expected_count": args.count, "network": result["network"], "images_sent": result["images_sent"],
                "requests": result.get("requests", 0), "generated": result.get("generated", 0),
                "reused": result.get("reused", 0) + result.get("skipped", 0), "local": result["local"],
                "new_cost_cny": result["new_cost_cny"], "timing_s": result["timing_s"],
                "next": ("打开 comparison，并用 detail 放大原标位。确认整块移除且纹理完整后再 audit --reviewed。"
                         if summary["detail_required"] else
                         "只打开 comparison。左原片，右为最大白底原尺寸。看清并核对通过后执行一次 audit --out 同一目录 --reviewed，"
                         "用返回的 files 交付。未看图、疑点未排除或缺件时不可确认。")}
    return result


def _process(args, work):
    direct = getattr(args, "direct", False)
    confirmed = getattr(args, "confirmed", False)
    if direct and (confirmed or args.expect is not None):
        raise ValueError("直接处理与已报价确认不能混用。")
    stop = {"status": "needs_review", "images_sent": 0, "network": False, "new_cost_cny": "0.00",
            "standard": args.standard}
    if getattr(args, "view", None) == "flat-lay" and not args.reference:
        return {**stop, "next": "只有明确要求展开时才做平铺。请提供同款同色展开参考图，暂不上传。"}
    if (args.occluded or "occluded" in args.issue) and not getattr(args, "reference", None):
        return {**stop, "next": "实物被遮挡。请先找同款同色无遮挡原图，缺少依据时不能猜补。"}
    if args.standard == "clean" and "uncertain-mark" in args.issue:
        return {**stop, "next": "请核实疑似品牌图案，避免误删商品本身的普通装饰。"}
    rows, target = _stage(args, work)
    if rows is None:
        return target
    if args.action == "quick" and (not direct or len(rows) != 1 or rows[0]["zones"]):
        raise ValueError("quick 仅支持明确要求直接处理的单张原片。")
    opts = _output_options(args, rows)
    _space(target, rows, opts)
    required = [row for row in rows if row["kind"] == "refine"]
    if args.action == "quick":
        rows[0]["full_review"] = True
        rows[0]["quick"] = True
    summary = dict(requested=len(rows), unique_images=len({r["sha256"] for r in rows}),
                   local=len(rows) - len(required), by_kind=dict(Counter(r["kind"] for r in rows)),
                   standard=args.standard, expected_count=args.count, sizes=opts["sizes"],
                   white_format=args.white_format,
                   network=False, images_sent=0, out=str(target), new_cost_cny="0.00")
    if required:
        params, selection = _plan(args, rows, target, work, opts)
        batch = None
        if getattr(args, "brief", None) and summary["unique_images"] > 1:
            batch = {"rows": rows, "target": str(target), "options": opts, "params": params,
                     "selection": selection, "summary": summary}
        repairs = {i: r["repair_master"] for i, r in enumerate(required, 1) if r.get("repair_master")}
        if direct:
            auth = ["--direct"]
            if args.max_cost_cny is not None:
                auth.extend(["--max-cost-cny", args.max_cost_cny])
        elif not confirmed:
            auth = []
            quote = _generate(params + ["--dry-run"], selection, batch, repairs)
            paid = quote["to_generate"] > 0
            if args.action == "quote" or paid:
                total = quote["estimate"]["total_cny"]
                if quote.get("needs_brief"):
                    next_step = quote["next"]
                elif args.action != "quote":
                    next_step = "兼容预检，未提交。明确要求处理用 cutout --direct。明确询价才向用户报人民币。"
                elif not paid:
                    next_step = "结果可复用，无需新增费用。"
                elif not quote["expect"]:
                    next_step = "当前只能估价。先在本机隐藏输入框配置火山方舟 API Key，再重新报价确认。"
                else:
                    next_step = ("按 price_breakdown 报上传范围、张数、单价和预计人民币总额。"
                                 "账户优惠及实际扣费以方舟账单为准。等本次确认。")
                return {**summary, **quote, "confirmation_required": paid,
                        "status": "quoted" if args.action == "quote" else "needs_confirmation",
                        "estimated_cost_cny": total, "charged_now_cny": "0.00", "next": next_step}
        elif not args.expect or not args.max_cost_cny:
            raise ValueError("按已接受的报价执行需要一次性确认码和本次人民币上限。")
        else:
            auth = ["--confirmed", "--expect", args.expect, "--max-cost-cny", args.max_cost_cny]
        for row in rows:
            delivery.validate_source(row)
        # Check the destination supports atomic writes before charging. On
        # failure preserve the provider ledger, not an empty delivery marker.
        delivery.start(target)
        try:
            result = _generate(params + auth, selection, batch, repairs)
            if result.get("batch"):
                return result
            if result.get("status") == "needs_key":
                return {**summary, **result, "delivery_ready": False}
            summary["_generation_s"] = result["elapsed_s"]
            summary.update(network=bool(result["requests"]), requests=result["requests"],
                           images_sent=result["images_sent"],
                           generated=result["succeeded"], reused=result["reused"], skipped=result["skipped"],
                           failed=result["failed"], pending=result["pending"], new_cost_cny=result["cost_estimate_cny"],
                           known_cost_estimate_cny=result["known_cost_estimate_cny"])
            if not result["ok"]:
                return {**summary, "status": "partial", "delivery_ready": False,
                        "errors": result["errors"][:5], "next": result["next"]}
            verified = arkgen.verified_outputs(params)
            summary["_export_start"] = time.monotonic()
            if args.compare:
                return _compare(args, target, work, opts, verified, summary)
            if len(required) != len(verified):
                raise ValueError("回执与原片数量不一致。")
            for row, line in zip(required, verified):
                _attach(row, line)
                # Direct runs without flagged regions go straight to a
                # full-image visual comparison. Never self-certify the result.
                if (direct or batch) and not row["zones"]:
                    row["full_review"] = True
            return _finish(rows, target, work, opts, summary)
        finally:
            marker = target / ".ecommerce-output"
            if target.is_dir() and marker.is_file() and list(target.iterdir()) == [marker]:
                marker.unlink()
                target.rmdir()
    if args.action == "quote":
        return {**summary, "status": "quoted", "confirmation_required": False, "to_generate": 0,
                "estimate": {"total_cny": 0.0}, "estimated_cost_cny": 0.0, "charged_now_cny": "0.00",
                "price_breakdown": [], "next": "无需新增费用，直接本地处理。"}
    if getattr(args, "confirmed", False):
        raise ValueError("本次没有新增费用，请勿传入旧确认码。")
    _open_target(target, rows, opts)
    summary["_export_start"] = time.monotonic()
    return _finish(rows, target, work, opts, summary)


def _verified_row(line, transparent=False):
    inputs = [describe(Path(path)) for path in line["inputs"]]
    if [f["sha256"] for f in inputs] != line["input_sha256"]:
        raise ValueError("精修输入已变化，请核实原图和全部参考图。")
    first = inputs[0]
    row = dict(first, name=Path(first["path"]).name, kind="refine", standard=line["standard"],
               additional=inputs[1:], alpha_required=transparent)
    _attach(row, line)
    return row


def _pair(verified):
    if len(verified) != 2 or {x["model"] for x in verified} != set(arkgen.COMPARISON_MODELS):
        raise ValueError("对比需要同一张原片在 5.5 和 5.0 Flash 各一张的回执。")
    a, b = verified
    for field in ("inputs", "input_sha256", "standard", "prompt_sha256", "size", "background", "view", "zones"):
        if a[field] != b[field]:
            raise ValueError("原图、参考、提示词、规格或背景不一致，不能当作同条件对比。")
    return sorted(verified, key=lambda x: arkgen.COMPARISON_MODELS.index(x["model"]))


def _preview(folder, files):
    """Label the proof sheet only. The product images are never annotated."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    from pictures import on_white
    canvas = Image.new("RGB", (1504, 563), "#eef1f3")
    draw = ImageDraw.Draw(canvas)
    for option in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", "C:/Windows/Fonts/arialbd.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if Path(option).is_file():
            try:
                font = ImageFont.truetype(option, 22)
                break
            except OSError:
                continue
    else:
        font = ImageFont.load_default()
    for index, (label, path) in enumerate(files):
        x = 14 + index * 496
        with Image.open(path) as im:
            thumb = on_white(ImageOps.exif_transpose(im).convert("RGBA"))
            thumb.thumbnail((484, 484), Image.Resampling.LANCZOS)
            draw.rectangle((x, 14, x + 483, 497), fill="white")
            canvas.paste(thumb, (x + (484 - thumb.width) // 2, 14 + (484 - thumb.height) // 2))
        draw.text((x + 242, 529), label, font=font, fill="#1a313b", anchor="mm")
    file = folder / "comparison.png"
    atomic(file, image_bytes(canvas))
    return str(file)


def _compare(args, target, work, opts, verified, summary):
    lines = _pair(verified)
    cards = [("Original", lines[0]["inputs"][0])]
    options = []
    for line in lines:
        label = arkgen.MODELS[line["model"]]["label"]
        sub = target / ("flash" if line["model"] == arkgen.FLASH_MODEL else "5.5")
        row = _verified_row(line, args.transparent)
        delivery.start(sub)
        result = _finish([row], sub, work, dict(opts, source_scope=None),
                         {"out": str(sub), "model": line["model"], "unit_cny": line["estimated_cny"]})
        options.append(result)
        if result["status"] == "ready_for_review":
            rendered = result["results"]["first"]["white"]
            cards.append((label + f"   /   CNY {line['estimated_cny']:.2f}", rendered))
    ready = len(cards) == 3
    preview = _preview(target, cards) if ready else None
    report = {"status": "comparison_ready" if ready else "partial", "comparison": preview,
              "delivery_ready": False, "choices": options,
              "next": "分别检查两个子目录的成品和放大细节，按原片保真度和费用择一。只能对选定的子目录验收打包。"}
    save_json(target / "comparison.json", report)
    return {**summary, **report}


def finish_generated(args, work, parameters):
    """Use only fully verified Ark outputs. Never accept a directory of arbitrary results."""
    verified = arkgen.verified_outputs(parameters)
    if not verified:
        raise ValueError("没有可核对的生成结果。")
    if args.select_model:
        model = arkgen.norm_model(args.select_model)
        verified = [line for line in _pair(verified) if model == line["model"]]
        if not verified:
            raise ValueError("请选择 5.5 或 flash。")
    elif args.compare:
        verified = _pair(verified)
    elif len({x["inputs"][0] for x in verified}) != len(verified):
        raise ValueError("同一原片有多个候选，使用 --compare 对照或 --select-model 选择一版。")
    rows = [_verified_row(line, args.transparent) for line in verified]
    if len(rows) > 1:
        try:
            parent = Path(os.path.commonpath([str(Path(x["path"]).parent) for x in rows]))
            if parent != Path(parent.anchor) and parent != Path.home():
                for entry in rows:
                    entry["name"] = Path(entry["path"]).relative_to(parent).as_posix()
        except ValueError:
            pass
    target = destination(args, rows[0]["path"], None, work.parent)
    opts = _output_options(args, rows[:1] if args.compare else rows)
    _open_target(target, rows, opts)
    report = {"network": False, "new_cost_cny": "0.00", "generated_verified": len(rows), "out": str(target)}
    if args.compare:
        return _compare(args, target, work, opts, verified, report)
    return _finish(rows, target, work, opts, report)
