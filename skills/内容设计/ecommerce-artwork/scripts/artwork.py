#!/usr/bin/env python3
"""Safe single-image and batch processing for PicWish China."""

import argparse
import csv
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from pricing import money, PRICE_DATE
from runtime import inspect, child_env, relative, node_path
from picwish_api import Client, Issue, api_key, decimal_text, form_data, points

# endpoint, units in HALF credits, max poll seconds, result field, fixed form fields
ROUTES = {
    "local": (None, 0, 0, None, {}),
    "cutout": (
        "visual/segmentation",
        1,
        60,
        "image",
        dict(type="object", format="png", crop=0, outline_border=0, return_type=1, output_type=1),
    ),
    "person": (
        "visual/segmentation",
        1,
        60,
        "image",
        dict(type="person", format="png", crop=0, outline_border=0, return_type=1, output_type=1),
    ),
    "correct": ("visual/correction", 6, 60, "image", dict(type=4, return_type=1)),
    "retouch": ("visual/retouching-collection", 6, 180, "image", dict(type=1)),
    "matte": ("visual/retouching-collection", 10, 180, "image", dict(type=9)),
    "metal": ("visual/retouching-collection", 10, 180, "image", dict(type=4)),
    "fabric": ("visual/retouching-collection", 10, 180, "image", dict(type=14)),
    "transparent": ("visual/retouching-collection", 10, 180, "image", dict(type=3)),
    "erase": ("visual/inpaint", 2, 60, "image", dict(return_type=1)),
    "enhance": ("visual/scale", 4, 60, "image", dict(type="clean", format="png", scale_factor=1)),
    "translate-ja": ("visual/image-translator", 10, 180, "image_url", dict(target_language="JPN")),
    "clothes": (
        "visual/r-clothing-segmentation",
        6,
        120,
        "clothes_masks",
        dict(class_type=1, output_type=1, detail_mode=1, quality=2),
    ),
}
MIB = 1024 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def show(data):
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def atomic(path, buf):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(buf)
            f.flush()
            os.fsync(f.fileno())
        # On Windows an open temporary file generally cannot be renamed.
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def save(path, data):
    atomic(path, (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())


@contextmanager
def exclusive(work):
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (work / ".picwish.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Issue("This workspace has another run in progress.") from None
        yield  # closing the file releases the lock on both platforms


def probe(buf, *, output=False):
    meta = inspect(buf, output)
    return {k: meta[k] for k in ("ext", "width", "height", "mode")} | {
        "sha256": sha(buf),
        "bytes": len(buf),
    }


def read_small(path, limit):
    if not path.is_file() or path.stat().st_size > limit:
        raise Issue("Input missing or over the documented byte limit.")
    with path.open("rb") as f:
        buf = f.read(limit + 1)
    if len(buf) > limit:
        raise Issue("Input changed or too large.")
    return buf


def recipe(source, route, mask=None):
    if route not in ROUTES:
        raise Issue("Unknown operation.")
    endpoint = ROUTES[route][0]
    limit = 10 if route == "translate-ja" else 50
    data = read_small(source, limit * 1000000)
    info = probe(data)
    longest = max(info["width"], info["height"])
    if route == "local":
        meta = inspect(data)
        if meta["low"] != 0 or meta["high"] < 128:
            raise Issue("Local framing needs a transparent background and a visible subject.")
    elif longest > (6000 if route == "translate-ja" else 4096):
        raise Issue("Resolution exceeds this endpoint's limit.")
    if route == "erase" and not mask:
        raise Issue("Erase needs a verified same-size black/white PNG mask.")
    mask_info = None
    if mask:
        if route != "erase" and endpoint != "visual/retouching-collection":
            raise Issue("Mask not supported for this operation.")
        matte = read_small(mask, limit * 1000000)
        mask_info = probe(matte)
        if (
            mask_info["ext"] != "png"
            or mask_info["mode"] not in ("1", "L")
            or (mask_info["width"], mask_info["height"]) != (info["width"], info["height"])
        ):
            raise Issue("Use a grayscale PNG mask with matching dimensions.")
        meta = inspect(matte)
        total = meta["width"] * meta["height"]
        if meta["black"] == total or (
            route == "erase" and (meta["black"] * 2 < total or meta["black"] + meta["white"] != total)
        ):
            raise Issue("Empty mask, or non-binary / over 50% erase mask.")
    return describe(route, info, mask_info)


def describe(route, info, mask_info):
    endpoint, half, timeout, field, params = ROUTES[route]
    if route == "enhance" and max(info["width"], info["height"]) > 2048:
        half = 6
    form = dict(sync=0, **params) if endpoint else {}
    identity = [endpoint, form, info["sha256"], (mask_info or {}).get("sha256")]
    key = sha(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode())
    return {
        "key": key,
        "route": route,
        "endpoint": endpoint,
        "half": half,
        "credits": decimal_text(Decimal(half) / 2),
        "timeout": timeout,
        "field": field,
        "params": form,
        "input": info,
        "mask": mask_info,
    }


def prepare_form(job, image, mask):
    uploads = {}
    for name, desc, path in [("image_file", job["input"], image), ("mask_file", job["mask"], mask)]:
        if desc:
            buf = read_small(path, desc["bytes"])
            if sha(buf) != desc["sha256"]:
                raise Issue("Source bytes changed after quote. No submission.")
            uploads[name] = (desc["ext"], buf)
    return form_data(job["params"], uploads)


def receipt(work, job):
    root = work / "jobs" / job["key"]
    file = root / "job.json"
    if not file.exists():
        if root.exists() or (work / "submissions" / job["key"]).exists():
            raise Issue("Orphaned job. Check it before any new charge.")
        return None
    data = json.loads(file.read_bytes())
    if data.get("request") != job or data.get("phase") not in {
        "submitting",
        "submitted",
        "processed",
        "failed",
        "saved",
    }:
        raise Issue("Existing receipt inconsistent. Reconcile manually.")
    if data["phase"] == "saved":
        files = data.get("files", {})
        if "image" not in files:
            raise Issue("No cached image. Reconcile the original task.")
        missing = False
        for name, desc in files.items():
            if name not in ("image", "mask") or desc.get("ext") not in ("png", "jpg", "webp"):
                raise Issue("Invalid receipt entry.")
            file = root / (name + "." + desc["ext"])
            if not file.exists():
                missing = True
            elif sha(read_small(file, 64 * MIB)) != desc["sha256"]:
                raise Issue("Changed cache. Preserve the existing file and check its origin.")
        if missing:
            data["phase"] = "processed"  # retry the GET only, keep earlier hashes
    return data


def match_account(client, saved):
    owner = getattr(client, "account_ref", None)
    if owner != saved.get("account_ref"):
        raise Issue("密钥与原任务不一致。请先用原账号核对，不会向新账号发起查询或扣费。")


def process(client, work, job, paths, allow_new=False, stop=None):
    if not job["endpoint"]:
        raise Issue("Local inputs never go to PicWish.")
    root = work / "jobs" / job["key"]
    tracker = root / "job.json"
    data = receipt(work, job)
    if not data:
        if not allow_new:
            raise Issue("No previous submission. No POST allowed.")
        form = prepare_form(job, *paths)
        if stop is not None and stop.is_set():
            raise Issue("Batch paused.")
        data = {
            "phase": "submitting",
            "request": job,
            "started": now(),
            "pricing_date": PRICE_DATE,
            "account_ref": getattr(client, "account_ref", None),
        }
        # This independent, create-only marker survives even if the result folder is moved.
        marker = work / "submissions" / job["key"]
        marker.parent.mkdir(mode=0o700, exist_ok=True)
        with marker.open("xb") as f:
            f.write(data["started"].encode())
            f.flush()
            os.fsync(f.fileno())
        save(tracker, data)  # A crash after this point must never cause another create.
        task = client.create(job["endpoint"], form)
        data.update(phase="submitted", task=task)
        save(tracker, data)
    if data["phase"] in ("failed", "submitting"):
        raise Issue("Previous failure or unknown POST. Check the original record before retrying.")
    if data["phase"] == "saved":
        return data
    match_account(client, data)
    result = client.poll(job["endpoint"], data["task"], job["timeout"])
    if type(result.get("state")) is not int or result["state"] > 1 or result["state"] == 0:
        raise Issue("Task is still pending. Use resume.")
    if result["state"] < 0:
        data.update(phase="failed", provider_state=result["state"], checked=now())
        save(tracker, data)
        raise Issue("Provider reported failure %d. No automatic resubmission." % result["state"])
    data.update(phase="processed", provider_state=1, checked=now())
    if result.get("use_point") is not None:
        price = points(result["use_point"])
        if price != points(data.setdefault("reported_credits", decimal_text(price))):
            data["conflict"] = {"new_credits": decimal_text(price)}
    if result.get("type") is not None and (
        job["endpoint"] == "visual/retouching-collection" or type(result["type"]) is int
    ):
        code = str(result["type"])
        model = int(code) if re.fullmatch(r"[0-9]{1,4}", code) else "invalid"
        if model != data.setdefault("returned_type", model):
            data["conflict"] = {"new_type": model}
    save(tracker, data)
    files = {}
    outputs = [("image", job["field"])]
    if (
        job["params"].get("output_type") == 1
        and job["endpoint"] == "visual/segmentation"
        and (result.get("mask") or "mask" in data.get("files", {}))
    ):
        outputs.append(("mask", "mask"))
    for label, field in outputs:
        # 佐糖 clothes 接口实际返回 class_masks={acc,clothes,dress,tops}，需取 clothes 子键
        value = result.get(field)
        if job["route"] == "clothes":
            masks = result.get("class_masks") or {}
            value = masks.get("clothes") or masks.get("dress") or masks.get("tops") or masks.get("acc")
        raw = client.result_bytes(value)
        info = probe(raw, output=True)
        target = root / (label + "." + info["ext"])
        if (label in data.get("files", {}) and data["files"][label] != info) or (
            target.exists() and sha(target.read_bytes()) != info["sha256"]
        ):
            raise Issue("Different download for same task. Original kept.")
        if not target.exists():
            atomic(target, raw)
        files[label] = info
    data.update(phase="saved", files=files, finished=now(), review="pending")
    save(tracker, data)
    return data


def credits(half):
    return decimal_text(Decimal(half) / 2)


def estimate(total, skipped=0, direct=0, redo=0, balance=None):
    """Skipped, direct correction and extra correction are disjoint."""
    if min(total, skipped, direct, redo) < 0 or skipped + direct + redo > total:
        raise Issue("Counts must be nonnegative, disjoint and within the input count.")
    base = total - skipped - direct
    half = base + 6 * (direct + redo)
    d = {
        "inputs": total,
        "skipped": skipped,
        "cutout": base,
        "direct_correction": direct,
        "correction_after_cutout": redo,
        "estimate": credits(half),
        "all_cutout_after_skips": credits(total - skipped),
        "all_correction_after_skips": credits(6 * (total - skipped)),
        "price_date": PRICE_DATE,
    }
    d["pricing"] = money(d["estimate"], balance)
    if balance is not None:
        delta = points(balance) - Decimal(half) / 2
        d.update(
            shortfall=decimal_text(max(-delta, Decimal(0))), unused=decimal_text(max(delta, Decimal(0)))
        )
    return d


def inputs(args):
    if args.input:
        yield (
            args.input.resolve(),
            args.route or "cutout",
            args.mask.resolve() if args.mask else None,
            "",
            "",
        )
        return
    if args.route or args.mask:
        raise Issue("Specify the route and mask in the CSV only.")
    base = args.csv.resolve().parent
    with args.csv.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        if (
            not {"source", "route"} <= set(fields)
            or len(set(fields)) != len(fields)
            or set(fields) - {"source", "route", "mask", "sku", "slot"}
        ):
            raise Issue("CSV columns: source,route,mask,sku,slot. First two required.")
        for row in reader:
            if (
                None in row
                or any(v is None or any(ord(c) < 32 for c in v) or len(v) > 4096 for v in row.values())
                or not row["source"]
                or not row["route"]
            ):
                raise Issue("Invalid CSV row %d." % reader.line_num)
            if any("://" in value for value in row.values()):
                raise Issue("Use local files and labels, never URLs.")
            yield (
                (base / row["source"]).resolve(),
                row["route"],
                (base / row["mask"]).resolve() if row.get("mask") else None,
                row.get("sku", ""),
                row.get("slot", ""),
            )


def digest(obj):
    return sha(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())


def make_plan(args, work):
    return quote_rows(inputs(args), work)


def quote_rows(records, work):
    rows, jobs, memo = [], {}, {}
    for n, (image, route, mask, sku, slot) in enumerate(records, 1):
        try:
            identity = (image, route, mask)
            if identity not in memo:
                memo[identity] = recipe(image, route, mask)
            job = memo[identity]
            key = job["key"]
            rel = relative(image, work)
            if key not in jobs:
                old = receipt(work, job) if job["endpoint"] else {"phase": "local"}
                jobs[key] = {
                    "request": job,
                    "source": rel,
                    "mask": relative(mask, work) if mask else None,
                    "at_quote": old["phase"] if old else "new",
                }
            rows.append(
                {
                    "source": rel,
                    "key": key,
                    "sku": sku,
                    "slot": slot,
                    "mask": relative(mask, work) if mask else None,
                }
            )
        except Issue as exc:
            raise Issue("Item %d: %s" % (n, exc)) from None
    if not rows:
        raise Issue("No items in list.")
    plan = {"version": 1, "price_date": PRICE_DATE, "jobs": jobs, "rows": rows}
    code = digest(plan)
    dest = work / "plans" / (code + ".json")
    if dest.exists() and json.loads(dest.read_bytes()) != plan:
        raise Issue("A different plan already exists at this path.")
    if not dest.exists():
        save(dest, plan)
    counts, by_route = {}, {}
    for entry in jobs.values():
        phase, req = entry["at_quote"], entry["request"]
        counts[phase] = counts.get(phase, 0) + 1
        if phase == "new":
            by_route[req["route"]] = by_route.get(req["route"], 0) + req["half"]
    return {
        "plan": code,
        "items": len(rows),
        "unique_jobs": len(jobs),
        "duplicate_rows": len(rows) - len(jobs),
        "phases": counts,
        "new_credits": credits(sum(by_route.values())),
        "new_credits_by_route": {k: credits(v) for k, v in by_route.items()},
        "over_10MB": sum(e["request"]["input"]["bytes"] > 10000000 for e in jobs.values()),
        "price_date": PRICE_DATE,
        "pricing": money(credits(sum(by_route.values()))),
        "network": False,
        "unsettled_plan": hold_code(work),
    }


def load_plan(work, code):
    if not re.fullmatch(r"[a-f0-9]{64}", code):
        raise Issue("Pass the complete plan digest printed by plan.")
    plan = json.loads((work / "plans" / (code + ".json")).read_bytes())
    if (
        digest(plan) != code
        or plan.get("version") != 1
        or plan.get("price_date") != PRICE_DATE
        or not plan["jobs"]
        or {r["key"] for r in plan["rows"]} != set(plan["jobs"])
    ):
        raise Issue("Plan changed or stale. Recheck the quote.")
    for key, entry in plan["jobs"].items():
        req = entry["request"]
        if (
            req["route"] not in ROUTES
            or req["key"] != key
            or req != describe(req["route"], req["input"], req["mask"])
        ):
            raise Issue("Plan route or pricing mismatch.")
    return plan


def resolve_paths(work, entry):
    return work / entry["source"], (work / entry["mask"] if entry.get("mask") else None)


def validate_sources(work, plan):
    seen = {}
    for row in plan["rows"]:
        req = plan["jobs"][row["key"]]["request"]
        image, mask = resolve_paths(work, row)
        key = image, req["route"], mask
        if key not in seen:
            seen[key] = recipe(image, req["route"], mask)
        if seen[key] != req:
            raise Issue("Input or duplicate changed after quote. Re-plan before upload.")


def discrepancy(data):
    if data.get("conflict"):
        return "Provider receipts conflict. Reconcile original task."
    job = data["request"]
    actual = data.get("reported_credits")
    if actual is not None and points(actual) != points(job["credits"]):
        return "Reported cost differed from quote. Check billing."
    if (
        job["endpoint"] == "visual/retouching-collection"
        and data.get("returned_type", job["params"]["type"]) != job["params"]["type"]
    ):
        return "Provider returned a different retouching model."
    return None


def scan(work, plan):
    states = {}
    for key, entry in plan["jobs"].items():
        req = entry["request"]
        if req["route"] == "local":
            states[key] = "local"
            continue
        prior = receipt(work, req)
        if not prior and entry["at_quote"] != "new":
            raise Issue("Receipt disappeared after quote. Do not resubmit.")
        states[key] = prior["phase"] if prior else "new"
        if prior and prior["phase"] == "saved" and discrepancy(prior):
            states[key] = "review_billing"
    return states


def hold_code(work):
    hold = work / "billing-hold.json"
    return json.loads(hold.read_bytes())["plan"] if hold.exists() else None


def reconcile(work, plan, code, current, log):
    """Keep a durable hold through errors/crashes, including incomplete batches."""
    hold = work / "billing-hold.json"
    open_group = json.loads(hold.read_bytes())
    if open_group["plan"] != code:
        raise Issue("Resolve the outstanding plan with resume before new work.")
    expected = Decimal(0)
    for key in open_group["keys"]:
        req = plan["jobs"][key]["request"]
        data = receipt(work, req)
        if not data:
            continue  # no intent marker or receipt, never submitted
        if data["phase"] != "saved" or discrepancy(data):
            raise Issue("Unsettled task or model/price discrepancy. No new submissions.")
        expected += points(req["credits"])
    delta = points(open_group["before"]) - current
    if delta != expected:
        raise Issue("Balance difference needs review. Check account activity.")
    save(
        log.with_name(log.stem + "-settlement-" + open_group["keys"][0] + ".json"),
        dict(open_group, after=decimal_text(current), verified=now()),
    )
    hold.unlink()


def present_quote(work, q, *, with_balance=False, scope=None, make_client=None):
    """Issue a private, one-use quote only after a read-only account check."""
    q = dict(q)
    amount = points(q["new_credits"])
    q.update(images_sent=0, confirmation_required=bool(amount), pricing=money(amount))
    if q["unsettled_plan"] or set(q["phases"]) - {"local", "saved", "new"}:
        q.update(needs_recovery=True, next="先恢复和核对原任务，未发新任务。")
        return q
    if not amount:
        return q
    if not with_balance:
        q.update(next="离线估算。实际处理前先用 --with-balance 核实补款金额并向用户报价。")
        return q
    try:
        if not make_client:
            from credentials import configured

            auth = configured()
            if not auth["key_configured"]:
                return {**q, **auth}
        client = (make_client or (lambda: Client(api_key())))()
        q["network"] = True
        funds = points(client.balance()["total"])
    except Issue as exc:
        return {**q, "balance_error": str(exc), "next": "无法查余额。先核实账户，再报价。未上传或扣费。"}
    q["pricing"] = money(amount, funds)
    if funds < amount:
        q.update(
            insufficient_balance=True, next="余额不足。仅提供补款估计，未购买。调整范围或补足后重新报价。"
        )
        return q
    record = {
        "version": 1,
        "plan": q["plan"],
        "scope": scope,
        "amount": decimal_text(amount),
        "pricing": q["pricing"],
        "account_ref": client.account_ref,
        "created": now(),
        "nonce": secrets.token_hex(16),
    }
    token = digest(record)
    save(work / "quotes" / (token + ".json"), record)
    q.update(
        expect=token, next="先报本次张数、操作、算粒、折合人民币和需另付金额。等用户明确确认后再执行。"
    )
    return q


def accept_quote(work, code, amount, client, expect, confirmed, scope):
    if not confirmed or not re.fullmatch("[a-f0-9]{64}", expect or ""):
        raise Issue("本次扣算粒前必须先报价，取得用户确认后才可使用本次确认码。")
    receipt_path = work / "quotes" / (expect + ".json")
    if not receipt_path.is_file() or receipt_path.is_symlink():
        raise Issue("未找到对应报价，请重新报价。")
    ticket = json.loads(read_small(receipt_path, 32768))
    if (
        digest(ticket) != expect
        or ticket["version"] != 1
        or ticket["plan"] != code
        or ticket["scope"] != scope
        or points(ticket["amount"]) != amount
        or ticket["pricing"] != money(amount, ticket["pricing"]["available_credits"])
    ):
        raise Issue("清单、内容、操作或报价已变化，请重新报价并确认。")
    match_account(client, ticket)
    used = receipt_path.with_suffix(".used")
    try:
        with used.open("xb") as f:
            f.write(now().encode("ascii"))
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        raise Issue("本次报价已用过，不能再次扣算粒。请重新报价。") from None


def execute(
    work, code, *, cap=None, workers=1, make_client=None, expect=None, confirmed=False, scope=None
):
    """No cap means GET-only recovery. One chargeable operation per new job."""
    plan = load_plan(work, code)
    jobs = plan["jobs"]
    states = scan(work, plan)
    new = [k for k, v in states.items() if v == "new"]
    pending = [k for k, v in states.items() if v in {"submitted", "processed"}]
    blocked = [k for k, v in states.items() if v in {"submitting", "failed", "review_billing"}]
    paying = cap is not None
    hold = work / "billing-hold.json"
    if paying and (blocked or pending or hold.exists()):
        raise Issue("Unsettled tasks. Use resume for existing IDs, then reconcile failures.")
    quoted = sum(j["request"]["half"] for j in jobs.values() if j["at_quote"] == "new")
    if paying and new and Decimal(quoted) / 2 > points(cap):
        raise Issue("Plan exceeds the authorized limit. No new submissions.")
    queue = new if paying else pending
    if paying:
        validate_sources(work, plan)
    amount = Decimal(sum(jobs[k]["request"]["half"] for k in new)) / 2 if paying else Decimal(0)
    report = {
        "started": now(),
        "plan": code,
        "mode": "run" if paying else "resume",
        "new_credits_ceiling": decimal_text(amount),
        "groups": 0,
        "saved_this_run": 0,
        "blocked": blocked,
        "errors": {},
    }
    retry_hold = not paying and hold_code(work) == code
    if not paying and hold.exists() and not retry_hold:
        report["errors"]["hold"] = "Another plan must be reconciled: " + hold_code(work)
    if not queue and not retry_hold:
        report.update(network=False, states=states, finished=now())
        return report

    if paying and not (confirmed and expect):
        raise Issue("每次扣算粒必须先报价并取得本次确认。")
    client = (make_client or (lambda: Client(api_key())))()
    if paying:
        if amount != Decimal(quoted) / 2:
            raise Issue("待收费项目已变化，请按剩余清单重新报价。")
        accept_quote(work, code, amount, client, expect, confirmed, scope)
        report["pricing"] = money(amount)
    if retry_hold:
        match_account(client, json.loads(hold.read_bytes()))
    log = work / "runs" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + code + ".json")
    report["network"] = True
    save(log, report)
    stop = threading.Event()

    def one(key):
        job = jobs[key]["request"]
        data = process(client, work, job, resolve_paths(work, jobs[key]), paying, stop)
        issue = discrepancy(data)
        if issue:
            if paying:
                stop.set()
            raise Issue(issue)
        return data

    before = None
    try:
        if paying:
            before = points(client.balance()["total"])
            report["before"] = decimal_text(before)
            report["pricing"] = money(amount, before)
            if before < amount:
                raise Issue("Insufficient credits for this plan. No new submissions.")
        pos = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            while pos < len(queue) and not stop.is_set():
                # Settle the first task alone, then each in-flight group before the next.
                step = 1 if pos == 0 and paying else workers
                group = queue[pos : pos + step]
                pos += len(group)
                expected = Decimal(sum(jobs[k]["request"]["half"] for k in group)) / 2
                batch = {"keys": group, "expected": decimal_text(expected if paying else Decimal(0))}
                report["groups"] += 1
                report["last_group"] = batch
                save(log, report)
                if paying:
                    save(
                        hold,
                        {
                            "plan": code,
                            "keys": group,
                            "before": decimal_text(before),
                            "started": now(),
                            "account_ref": getattr(client, "account_ref", None),
                        },
                    )
                handles = {pool.submit(one, k): k for k in group}
                for handle in as_completed(handles):
                    key = handles[handle]
                    try:
                        handle.result()
                        report["saved_this_run"] += 1
                    except Exception as exc:
                        report["errors"][key] = str(exc) if isinstance(exc, Issue) else type(exc).__name__
                        if paying:
                            stop.set()
                if paying:
                    after = points(client.balance()["total"])
                    batch["balance_change"] = decimal_text(before - after)
                    report["after"] = decimal_text(after)
                    reconcile(work, plan, code, after, log)
                    before = after
                save(log, report)
        if retry_hold:
            reconcile(work, plan, code, points(client.balance()["total"]), log)
    except Issue as exc:
        report["errors"]["batch"] = str(exc)
    finally:
        report["finished"] = now()
        save(log, report)
    report["states"] = scan(work, plan)
    save(log, report)
    return report


def render_inputs(work, code):
    plan = load_plan(work, code)
    states = scan(work, plan)
    validate_sources(work, plan)
    items = {}
    for key, item in plan["jobs"].items():
        job = item["request"]
        src, check = None, None
        if job["route"] == "local":
            src, check = work / item["source"], job["input"]["sha256"]
        elif states[key] == "saved" and job["route"] in {"cutout", "person", "correct"}:
            desc = receipt(work, job)["files"]["image"]
            src, check = work / "jobs" / key / ("image." + desc["ext"]), desc["sha256"]
        items[key] = {
            "route": job["route"],
            "state": states[key],
            "sha256": check,
            "source": str(src) if src else None,
        }
    return plan["rows"], items


def render_plan(args, work):
    rows, items = render_inputs(work, args.plan)
    opts = {
        "plan": args.plan,
        "rows": rows,
        "jobs": items,
        "destination": str(args.out.resolve()),
        "sizes": args.sizes,
        "jpg": args.jpg,
        "proof": args.proof,
        "contact": args.contact,
        "unsettled": hold_code(work),
    }
    node = Path(__file__).with_name("batch.cjs")
    return subprocess.run(
        [node_path(), str(node)], input=json.dumps(opts).encode(), env=child_env()
    ).returncode


def parser():
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = ap.add_subparsers(dest="action", required=True)
    actions.add_parser("balance", help="Read account balance only.")
    calc = actions.add_parser("estimate", help="Offline comparison. No files or network.")
    calc.add_argument("--total", type=int, required=True)
    for field in ("skipped", "direct", "redo"):
        calc.add_argument("--" + field, type=int, default=0)
    calc.add_argument("--balance")
    for action, desc in [
        ("plan", "Quote inputs. Optional account check, no image uploads."),
        ("run", "Submit a specific quoted plan."),
        ("resume", "Recover existing task IDs only."),
        ("status", "Inspect local receipts."),
        ("render", "Offline SKU framing and exception report."),
    ]:
        p = actions.add_parser(action, help=desc, allow_abbrev=False)
        p.add_argument(
            "--work", type=Path, required=True, help="Reuse the private workspace for all retries."
        )
        if action == "plan":
            src = p.add_mutually_exclusive_group(required=True)
            src.add_argument("--input", type=Path)
            src.add_argument("--csv", type=Path)
            p.add_argument("--route", choices=sorted(ROUTES))
            p.add_argument("--mask", type=Path)
            p.add_argument(
                "--with-balance",
                action="store_true",
                help="Check available credits and prepare a one-use quote.",
            )
        else:
            p.add_argument("--plan", required=True, help="Full digest from plan.")
        if action in ("run", "resume"):
            p.add_argument("--workers", type=int, choices=range(1, 5), default=1)
        if action == "run":
            p.add_argument("--max-credits", required=True, type=points)
            p.add_argument("--expect", required=True)
            p.add_argument(
                "--confirmed",
                action="store_true",
                required=True,
                help="Only after the user has accepted this specific quote.",
            )
        if action == "render":
            p.add_argument("--out", required=True, type=Path)
            p.add_argument("--sizes", default="1088")
            for option in ("proof", "jpg", "contact"):
                p.add_argument("--" + option, action="store_true")
    return ap


def main():
    args = parser().parse_args()
    if args.action == "estimate":
        show(estimate(args.total, args.skipped, args.direct, args.redo, args.balance))
        return 0
    if args.action == "balance":
        show(Client(api_key()).balance())
        return 0
    work = args.work.resolve()
    with exclusive(work):
        if args.action == "plan":
            show(present_quote(work, make_plan(args, work), with_balance=args.with_balance))
        elif args.action == "status":
            show({"states": scan(work, load_plan(work, args.plan)), "unsettled_plan": hold_code(work)})
        elif args.action == "render":
            return render_plan(args, work)
        else:
            result = execute(
                work,
                args.plan,
                cap=getattr(args, "max_credits", None),
                workers=args.workers,
                expect=getattr(args, "expect", None),
                confirmed=getattr(args, "confirmed", False),
            )
            states = list(result.pop("states").values())
            result["counts"] = {s: states.count(s) for s in sorted(set(states))}
            show(result)
            if result["errors"] or result["blocked"]:
                return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Issue as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, csv.Error) as exc:
        print("Check input or saved files (%s)." % type(exc).__name__, file=sys.stderr)
        sys.exit(2)
