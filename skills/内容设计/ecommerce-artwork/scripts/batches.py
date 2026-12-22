"""Local, resumable visual checkpoints between paid batches.

The transport validates the full order before the first sample. No executable
credentials, raw chat, or user-provided shell commands are stored here.
"""
import argparse
from decimal import Decimal
from pathlib import Path
import secrets

import arkgen
from ark_ledger import ArkError, fingerprint, open_ledger, private_dir
import delivery
from pictures import scan, secure_bytes
import recognize


def _stages(rows, limit):
    # Different products or different props never share a pilot. An exact
    # duplicate stays with its original, even across directory boundaries.
    groups = {}
    for row in rows:
        groups.setdefault(row["group"], {}).setdefault(row["sha256"], []).append(row)
    for group, variants in groups.items():
        sample = next(v for v in variants.values() if any(r["sample"] for r in v))
        if sample[0]["kind"] != "refine":
            sample = next((v for v in variants.values() if v[0]["kind"] == "refine"), sample)
        yield {"group": group, "pilot": True, "ids": [r["index"] for r in sample]}
        remaining = [v for v in variants.values() if v is not sample]
        for i in range(0, len(remaining), limit):
            yield {"group": group, "pilot": False,
                   "ids": [r["index"] for v in remaining[i:i + limit] for r in v]}


def _source_check(batch, work):
    target = Path(batch["target"])
    scope = batch["options"]["source_scope"]
    directory = None
    if scope:
        args = argparse.Namespace(input=None, desktop=None, desktop_folder=None, **scope)
        files, directory, excluded = recognize.gather(args, work)
        if excluded or [str(p) for p in files] != [r["path"] for r in batch["rows"]]:
            raise ValueError("原片目录增减或顺序变化，已停止后续提交。")
    if delivery.reserve(target, directory, work.parent) != target:
        raise ValueError("交付路径变化。")
    for row in batch["rows"]:
        delivery.validate_source(row)
        if row.get("kind") != "refine":
            secure_bytes(row["master"], row["master_sha256"])


def _receipt(batch, stage, report=None):
    current = batch["steps"].index(stage)
    return {"batch": batch["id"], "stage": current + 1, "stages": len(batch["steps"]),
            "pilot": stage["pilot"], "group": stage["group"], "source_ids": stage["ids"],
            "requested": len(batch["rows"]), "out": stage.get("out"), "final_out": batch["target"],
            "passed_parts": [s["out"] for s in batch["steps"][:current]],
            "not_started_ids": [i for s in batch["steps"][current + 1:] for i in s["ids"]],
            "cumulative_estimate_cny": float(batch["spent"]), "delivery_ready": False,
            "network": False, "images_sent": 0, "requests": 0, "new_cost_cny": "0.00",
            **({"review": report} if report is not None else {})}


def _step(batch, args, jobs, meta, meta_digest, ledger, key, key_source, work):
    """One pilot or at most one worker wave, never the remaining directory."""
    stage = batch["steps"][batch["position"]]
    rows = [batch["rows"][i - 1] for i in stage["ids"]]
    plan = {r["index"]: j for r, j in zip((r for r in batch["rows"] if r["kind"] == "refine"), jobs)}
    chosen = [plan[r["index"]] for r in rows if r["kind"] == "refine"]
    pending = [j for j in chosen if j.mode == "request"]
    if len(pending) > (1 if stage["pilot"] else min(4, args.concurrency)):
        raise ArkError("当前阶段的生成数超出验样或并发范围。未提交。")
    if any(j.action not in batch["authorized"] for j in pending):
        raise ArkError("本应复用的文件缺失或处理要求已变化，不得补扣。")
    cost = sum((Decimal(str(j.estimate["total_cny"])) for j in pending), Decimal(0))
    if cost + Decimal(batch["spent"]) > Decimal(batch["cap"]):
        raise ArkError("原批次预算不足，未提交。")
    bundle = work / "batches" / batch["id"] / str(batch["position"] + 1)
    if bundle.resolve() != bundle:
        raise ValueError("批次候选目录异常。")
    delivery.start(bundle)
    stage.update(out=str(bundle))
    # Persist intent before any network operation. After a crash do not infer
    # which unsaved responses were billed, or authorize the next wave.
    batch["state"] = "executing"
    ledger.save_batch(batch)
    skipped = [{"row": j.row} for j in chosen if j.mode == "skip"]
    if chosen:
        result = arkgen._execute(args, chosen, skipped, meta, meta_digest, ledger, key, key_source, cost, cost)
    else:
        result = dict(ok=True, requests=0, images_sent=0, pending=0, succeeded=0, reused=0, skipped=0,
                      cost_estimate_cny=0, known_cost_estimate_cny=0, elapsed_s=0)
    batch["spent"] = str(Decimal(batch["spent"]) + Decimal(str(result["known_cost_estimate_cny"])))
    stage.update(requests=result["requests"], paid_estimate=result["cost_estimate_cny"])
    receipt = {**_receipt(batch, stage), "requests": result["requests"], "images_sent": result["images_sent"],
               "network": bool(result["requests"]), "new_cost_cny": result["cost_estimate_cny"],
               "pending": result["pending"], "generated": result["succeeded"], "reused": result["reused"],
               "skipped": result["skipped"], "_generation_s": result["elapsed_s"]}
    if not result["ok"]:
        batch["state"] = "stopped"
        ledger.save_batch(batch)
        return {**receipt, "status": "partial", "errors": result["errors"], "pending_ids": result["pending_ids"],
                "cumulative_estimate_cny": None if result["pending"] else float(batch["spent"]),
                "next": "本批已停止。先核对 pending 和已存回执。用 recover 找回成功项，禁止整批重发。"}
    for row in rows:
        if row["kind"] == "refine":
            job = plan[row["index"]]
            cached = arkgen._cache(job, ledger, local=True)
            if not cached or row["sha256"] != job.refs[0]["sha256"] or row["path"] != str(job.refs[0]["path"]):
                raise ArkError("未找到与原片位置和要求匹配的成功回执，停止下一批。")
            row.update(master=str(job.output), master_sha256=cached["sha256"],
                       model=job.opts.model, prompt_sha256=arkgen.digest(job.prompt.encode()),
                       full_review=not row["zones"])
    # Final originals are copied once, after review, outside this private staging area.
    summary = delivery.build(bundle, rows, work,
                             **dict(batch["options"], source_scope=None, originals=False))
    review = delivery.review(bundle, work)
    stage["manifest"] = delivery.load(bundle, work)[0]["manifest_sha256"]
    batch["state"] = "review" if summary["complete"] else "stopped"
    ledger.save_batch(batch)
    return {**receipt, "status": "batch_review" if summary["complete"] else "partial",
            "review": review, "results": summary,
            "next": ("逐项对照原图和最大白底。按需用 detail 核对标位，再填 review.template。"
                     "advance --batch 本批编号 --decisions 本轮表 将在全部通过后继续原计划，可能计费。"
                     "有问题填 reject 和具体原因或 pending，禁止把候选当成品。"
                     if summary["complete"] else "本轮有失败项，已停止。只核对具体问题，禁止整批重跑。")}


def begin(spec, args, jobs, meta, meta_digest, ledger, key, key_source, total, repairs):
    """Called under the same ledger lock as full-roster pricing and authorization."""
    batch_id = secrets.token_hex(16)
    batch = {**spec, "id": batch_id, "state": "starting", "position": 0,
             "account": fingerprint([batch_id, key]), "spent": "0", "cap": str(total),
             "actions": [j.action for j in jobs], "repairs": repairs or {},
             "checked_refs": {ref["sha256"]: {k: v for k, v in ref.items() if k != "path"}
                              for job in jobs for ref in job.refs},
             "authorized": [j.action for j in jobs if j.mode == "request"],
             "steps": list(_stages(spec["rows"], min(args.concurrency, 4)))}
    ledger.save_batch(batch, first=True)
    return _step(batch, args, jobs, meta, meta_digest, ledger, key, key_source, recognize.home_ok())


def _assemble(batch, ledger, work):
    rows = batch["rows"]
    target = Path(batch["target"])
    opts = batch["options"]
    selected = {}
    for step in batch["steps"]:
        folder = Path(step["out"])
        anchor, manifest = delivery.load(folder, work)
        if step["manifest"] != anchor["manifest_sha256"]:
            raise ValueError("原分组清单不一致。")
        for src, item in zip(anchor["sources"], manifest["items"]):
            selected[src["path"]] = folder, src, item
    if len(selected) != len(rows) or {r["path"] for r in rows} != set(selected):
        raise ValueError("原目录与复核范围不一致。")
    delivery.start(target)
    summary = delivery.combined(target, rows, work, selected, opts["sizes"], opts["jpg"],
                                opts["originals"], opts["source_scope"], jpg_only=opts.get("jpg_only", False))
    report = delivery.audit(target, work, reviewed=True)
    batch["state"] = "complete" if report["delivery_ready"] else "stopped"
    ledger.save_batch(batch)
    return {**report, "batch": batch["id"], "out": str(target), "results": summary, "images_sent": 0,
            "requests": 0, "new_cost_cny": "0.00", "cumulative_estimate_cny": float(batch["spent"])}


def status(batch_id, work):
    """A status request is never a continuation or a replay of a paid plan."""
    with open_ledger(readonly=True) as ledger:
        batch = ledger.load_batch(batch_id)
        step = batch["steps"][min(batch["position"], len(batch["steps"]) - 1)]
        result = _receipt(batch, step)
        result.update(status="batch_status", state=batch["state"])
        if batch["state"] == "complete":
            result.update(out=batch["target"], next="已结束。请核对最终目录和原验收结果，不再提交。")
        elif batch["state"] == "review":
            part = Path(step["out"])
            if delivery.load(part, work)[0]["manifest_sha256"] != step["manifest"]:
                raise ValueError("本轮复核清单不符。")
            review = delivery.review(part, work)
            result.update(review=review, next="只查询了本机进度。按本轮编号复核。未继续收费。")
        else:
            # A crash may have left an intent with no local result or price.
            result.update(cumulative_estimate_cny=None,
                          next="未取得完整的本轮回执。查 pending、原账单和 recover，禁止整批重发。")
        return result


def advance(batch_id, decisions, work):
    with open_ledger() as ledger:
        batch = ledger.load_batch(batch_id)
        if batch["state"] != "review":
            raise ArkError("批次已完成、已停止或有未核实的执行记录。查原回执，不可重复提交。")
        step = batch["steps"][batch["position"]]
        folder = Path(step["out"])
        if delivery.load(folder, work)[0]["manifest_sha256"] != step["manifest"]:
            raise ValueError("本轮复核清单不符。")
        review = delivery.review(folder, work, decisions)
        if review["rejected_ids"] or review["pending_ids"]:
            return {**_receipt(batch, step, review), "status": "batch_paused",
                    "next": "有拒收或待查项。已保留通过项，未提交下一组。核实待查项，仅在明确要求时修正已拒收项。"}
        _source_check(batch, work)
        for prior in batch["steps"][:batch["position"]]:
            part = Path(prior["out"])
            anchor, doc = delivery.load(part, work)
            statuses = delivery.review_status(part, work, doc)
            if (prior["manifest"] != anchor["manifest_sha256"] or not statuses
                    or set(statuses.values()) != {"pass"}):
                raise ValueError("前面已复核的原片、成品或决定变化，停止后续提交。")
        batch["position"] += 1
        if batch["position"] == len(batch["steps"]):
            return _assemble(batch, ledger, work)
        args = arkgen.build_parser().parse_args(["generate", *batch["params"], "--direct"])
        jobs, _, meta, meta_digest, _ = arkgen._plan(
            args, ledger, selection=batch["selection"], checked_refs=batch.get("checked_refs"))
        if [j.action for j in jobs] != batch["actions"]:
            raise ArkError("原片、模型、参考或处理要求变化，停止后续提交。")
        key, key_source = arkgen.resolve_key()
        if not key or fingerprint([batch_id, key]) != batch["account"]:
            raise ArkError("当前配置与最初批次不符，未提交。")
        repairs = {int(k): v for k, v in batch["repairs"].items()}
        arkgen._check_history(jobs, ledger, repairs=repairs)
        result = _step(batch, args, jobs, meta, meta_digest, ledger, key, key_source, work)
        result.pop("_generation_s", None)
        return result


def recover(args, work):
    """Find previous generations by exact original bytes, independently of today's prompt."""
    from workflow import delivery_options
    files, scope, excluded = recognize.gather(args, work)
    rows, errors = scan(files, scope)
    if errors or excluded:
        raise ValueError("原片不可读，未找回候选。")
    dest = delivery.reserve(args.out, scope, work.parent)
    export = delivery_options(args)
    found = {r["sha256"]: {} for r in rows}
    unresolved = set()
    if not (private_dir() / "ledger.sqlite3").is_file():
        return {"status": "needs_review", "network": False, "images_sent": 0, "requests": 0,
                "new_cost_cny": "0.00", "delivery_ready": False, "recovered": 0,
                "needs_selection": [{"id": r["index"], "name": r["name"], "matches": 0,
                                     "pending": None, "candidates": []} for r in rows],
                "next": "本机尚无回执。请在生成设备找回，或用 local --input 和 --candidate 配对。禁止自动重做。"}
    with open_ledger(readonly=True) as ledger:
        for source, _, state, rec in ledger.prior_sources(set(found)):
            if source not in found:
                continue
            if state == "pending":
                unresolved.add(source)
                continue
            if state != "done" or not rec.get("ok"):
                continue
            try:
                entry = rec["written"][0]
                path = Path(entry["path"])
                if (not path.is_absolute() or entry["sha256"] in found[source] or path.is_symlink()
                        or arkgen._target(path, read_only=True) != path):
                    continue
                secure_bytes(path, entry["sha256"])
                references = [{"path": p, "sha256": k}
                              for p, k in zip(rec["inputs"][1:], rec["input_sha256"][1:])]
                if len(references) != len(rec["inputs"]) - 1:
                    continue
                for other in references:
                    delivery.validate_source(other)
                found[source][entry["sha256"]] = {
                    "master": str(path), "master_sha256": entry["sha256"], "model": rec["model"],
                    "prompt_sha256": rec["prompt_sha256"], "additional": references,
                    "view": rec["view"], "zones": rec["zones"], "standard": rec["standard"]}
            except (OSError, KeyError, IndexError, ValueError, TypeError, ArkError):
                continue
    missing = []
    for row in rows:
        choices = found[row["sha256"]]
        # Existing paid candidates predate the current label instruction.
        # A white background cannot certify a blank tab, even without OCR.
        row.update(kind="refine", standard="clean", full_review=True, tag_check=True)
        if len(choices) != 1 or row["sha256"] in unresolved:
            missing.append({"id": row["index"], "name": row["name"], "matches": len(choices),
                            "pending": row["sha256"] in unresolved,
                            "candidates": [item["master"] for item in choices.values()]})
        else:
            row.update(next(iter(choices.values())))
    summary = {"network": False, "images_sent": 0, "requests": 0, "new_cost_cny": "0.00",
               "delivery_ready": False, "needs_selection": missing, "recovered": len(rows) - len(missing)}
    if not summary["recovered"]:
        return {**summary, "status": "needs_review",
                "next": "未能唯一配对。先查 pending 或从原设备找回。已有外部结果用 local --candidate 与原片配对，禁止自动重做。"}
    delivery.start(dest)
    scope_info = {"folder": str(scope), "recursive": args.recursive} if scope else None
    results = delivery.build(dest, rows, work, **export, source_scope=scope_info)
    return {**summary, "out": str(dest), "results": results, "review": delivery.review(dest, work),
            "status": "ready_for_review" if results["complete"] else "partial",
            "next": "旧成品按现行清理要求逐图核对，包括整块无字缝标、铭牌和道具。单独处置缺件、待核项，禁止整批重做。"}
