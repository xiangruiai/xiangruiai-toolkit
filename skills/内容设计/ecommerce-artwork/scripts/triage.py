"""Content-bound, offline visual decisions. Never treat a pre-screen as an approval."""

import json
import secrets

from pictures import atomic, digest, save_json, secure_bytes


def required(manifest):
    # Mixed, all-white and imported batches need the same per-photo decisions.
    return len({i["source_sha256"] for i in manifest["items"]}) > 1


def empty(manifest):
    return {i["id"]: {"id": i["id"], "status": "pending"} for i in manifest["items"]}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("复核表包含重复字段。")
    return result


def _parse(path, manifest, *, private=False):
    data = json.loads(secure_bytes(path).decode("utf-8-sig"), object_pairs_hook=_unique)
    if private:
        binding = data.pop("binding", None) if isinstance(data, dict) else None
        if binding is None or binding != digest([manifest, data]):
            raise ValueError("私有记录校验失败。")
    if (not isinstance(data, dict) or set(data) != {"id", "items"} or data["id"] != manifest["id"]
            or not isinstance(data["items"], list) or not data["items"]):
        raise ValueError("复核记录必须使用本批 id 和非空 items 清单。")
    parsed = {}
    for row in data["items"]:
        if (not isinstance(row, dict) or set(row) - {"id", "status", "reason"}
                or type(row.get("id")) is not int or not 1 <= row["id"] <= manifest["total"]
                or row["id"] in parsed or row.get("status") not in ("pass", "reject", "pending")):
            raise ValueError("逐图复核需要不重复的有效编号和 pass、reject 或 pending。")
        reason = row.get("reason", "")
        if (not isinstance(reason, str) or len(reason) > 1000
                or (row["status"] == "reject" and not reason.strip())):
            raise ValueError("退回时请写明原图上需要修正的具体物件和位置，原因限 1000 字。")
        parsed[row["id"]] = row
    return parsed


def _files(work, manifest):
    path = work / "deliveries" / (manifest["id"] + "-triage.json")
    return path, path.with_suffix(".registered")


def _rejection(work, item):
    # A new folder, size or prompt does not make the same rejected master
    # acceptable. Do not generalize a rejection to a different product/edit.
    key = digest([item["source_sha256"], item.get("master_sha256"), item["standard"]])
    return work / "deliveries" / "rejections" / (key + ".json")


def rejected(work, source, master, standard):
    path = _rejection(work, {"source_sha256": source, "master_sha256": master, "standard": standard})
    return path.exists() or path.is_symlink()


def _candidate(work, source):
    return work / "deliveries" / "existing" / (digest(source) + ".json")


def has_candidate(work, source):
    path = _candidate(work, source)
    return path.exists() or path.is_symlink()


def remember_candidate(work, item, token):
    # Imported output from another device has no corresponding local charge
    # record. Do not let a new output directory turn it into a fresh order.
    path = _candidate(work, item["source_sha256"])
    if not path.exists():
        try:
            save_json(path, {"id": token, "item": item["id"]})
        except FileExistsError:
            pass


def _prior_rejections(work, manifest, rows):
    for item in manifest["items"]:
        if not item.get("master_sha256"):
            continue
        marker = _rejection(work, item)
        if marker.is_symlink():
            raise ValueError("拒收记录异常。")
        if not marker.exists():
            continue
        record = json.loads(secure_bytes(marker))
        if (record.get("key") != marker.stem or not isinstance(record.get("reason"), str)
                or not record["reason"].strip()):
            raise ValueError("拒收记录与候选不符。")
        if rows is None:
            rows = empty(manifest)
        index = item["id"]
        if rows[index]["status"] != "reject":
            rows[index] = {"id": index, "status": "reject", "reason": record["reason"]}
    return rows


def read(work, manifest):
    path, marker = _files(work, manifest)
    if not (path.exists() or path.is_symlink() or marker.exists() or marker.is_symlink()):
        return _prior_rejections(work, manifest, empty(manifest) if required(manifest) else None)
    try:
        rows = _parse(path, manifest, private=True)
        if len(rows) != manifest["total"] or secure_bytes(marker) != digest(manifest).encode("ascii"):
            raise ValueError
        return _prior_rejections(work, manifest, rows)
    except (OSError, ValueError):
        raise ValueError("逐图复核记录缺失或与原片、成品清单不符，禁止交付。") from None


def save(work, manifest, rows):
    """Called only under the delivery lock or for a brand new combined result."""
    path, marker = _files(work, manifest)
    # A write-once marker catches a deleted ledger even for an optional review.
    # All subsequent updates replace exactly one complete file, even on a crash.
    if not marker.exists():
        atomic(marker, digest(manifest).encode("ascii"))
    record = {"id": manifest["id"], "items": list(rows.values())}
    record["binding"] = digest([manifest, record])
    save_json(path, record, replace=True)


def blocked(checks):
    """A missing file blocks its own source. A changed roster affects the whole selection."""
    invalid = set(checks["detail_needed"])
    for problem in checks["issues"]:
        if "id" not in problem:
            return set(range(1, checks["total"] + 1))
        invalid.add(problem["id"])
    if checks["unexpected"]:
        return set(range(1, checks["total"] + 1))
    return invalid


def checked(work, manifest, checks, *, decisions=None, start=False):
    """Updates are validated in full before any are saved. Never auto-approve unlisted IDs."""
    rows = read(work, manifest)
    if rows is None and not start:
        return None
    invalid = blocked(checks)
    rows = rows or empty(manifest)
    updates = _parse(decisions.expanduser(), manifest) if decisions is not None else {}
    changed = start and not _files(work, manifest)[0].exists()
    for index, row in updates.items():
        # The blank rows in a partially filled template are not new decisions.
        if row["status"] == "pending":
            continue
        if row["status"] == "pass" and index in invalid:
            raise ValueError(f"第 {index} 张仍有文件异常或缺少指定的细节对照，不能登记通过。")
        if rows[index]["status"] == "reject" and row["status"] != "reject":
            raise ValueError(f"第 {index} 张已退回，请用核实后的替代候选合并，禁止覆盖退回记录。")
        if row != rows[index]:
            rows[index] = row
            changed = True
    for index in invalid:
        if rows[index]["status"] == "pass":
            rows[index] = {"id": index, "status": "pending"}
            changed = True
    if changed:
        for index, entry in updates.items():
            item = manifest["items"][index - 1]
            if entry["status"] == "reject" and item.get("master_sha256"):
                if item["kind"] != "refine":
                    remember_candidate(work, item, manifest["id"])
                marker = _rejection(work, item)
                if not marker.exists():
                    try:
                        save_json(marker, {"key": marker.stem, "reason": entry["reason"]})
                    except FileExistsError:
                        pass  # Concurrent rejection of another copy of this candidate.
        _prior_rejections(work, manifest, rows)
        save(work, manifest, rows)
    return rows


def groups(rows):
    return {key: [i for i, row in rows.items() if row["status"] == state]
            for state, key in (("pass", "approved_ids"), ("reject", "rejected_ids"), ("pending", "pending_ids"))}


def _publish(directory, name, data):
    """Never replace an operator's edited template or any pre-existing file."""
    path = directory / f"{name}-{digest(data)[:16]}.json"
    if path.exists() or path.is_symlink():
        try:
            if json.loads(secure_bytes(path)) == data:
                return str(path)
        except (OSError, ValueError):
            pass
        path = directory / f"{name}-{secrets.token_hex(8)}.json"
    save_json(path, data)
    return str(path)


def summary(out, work, anchor, manifest, rows, checks):
    directory = out / "review"
    private = work / "deliveries" / manifest["id"]
    if not directory.is_dir() or directory.resolve() != directory or private.is_symlink():
        raise ValueError("复核输出目录异常。")
    rejected, pending, approved = [], [], []
    detail = set(checks["detail_needed"])
    groups_by_state = {"reject": rejected, "pending": pending, "pass": approved}
    for source, item in zip(anchor["sources"], manifest["items"]):
        decision = rows[item["id"]]
        white = max((r for r in item["files"] if r["path"].startswith("white/") and r["format"] == "PNG"),
                    key=lambda r: r["width"], default=None)
        entry = {**decision, "source": source["path"], "source_sha256": item["source_sha256"],
                 "master_sha256": item.get("master_sha256"), "max_white": str(out / white["path"]) if white else None,
                 "max_white_sha256": white["sha256"] if white else None,
                 "subject": item.get("subject", ""), "keep": item.get("keep", ""),
                 "remove": item.get("remove", ""), "standard": item["standard"],
                 "tag_check": item.get("tag_check", False), "detail_needed": item["id"] in detail,
                 "zones": item.get("zones", []), "reasons": item["reasons"]}
        groups_by_state[decision["status"]].append(entry)
    data = {"id": manifest["id"], **groups(rows), "rejected": rejected, "pending": pending,
            "issues": checks["issues"], "unexpected": checks["unexpected"]}
    # Absolute original paths and rejection notes never travel with a customer delivery.
    report = _publish(private, "review", {**data, "approved": approved})
    template = None
    if pending:
        blank = [{"id": item["id"], "status": "pending"} for item in pending]
        template = _publish(directory, "decisions", {"id": manifest["id"], "items": blank})
    if pending:
        step = ("逐项对照原片和最大白底。对 clean 图核对外物、无字布标和金属铭牌已整块去除。"
                "需放大的项目用 detail。只为已查项填写 pass 或 reject 及具体原因，再用 review --decisions 登记。"
                "已通过项保留，待查项先核查。仅退回项可按原因另行处理，禁止整批重跑。")
    elif rejected:
        step = "保留通过项。仅核实退回项中的具体问题和原图，禁止整批重跑或直接打包。"
    else:
        step = "已逐张登记通过。用 audit --reviewed 验收文件，按需加 --pack 打包。"
    return {**data, "status": "review_required" if pending or rejected else "review_complete",
            "out": str(out), "total": len(rows), "report": report, "template": template,
            "network": False, "requests": 0, "images_sent": 0, "new_cost_cny": "0.00",
            "delivery_ready": False, "next": step}
