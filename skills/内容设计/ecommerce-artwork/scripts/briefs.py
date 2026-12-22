"""Map a visual inspection to immutable source positions, before any paid work."""

import json
import secrets
from pathlib import Path

from pictures import digest, save_json, secure_bytes
import regions


def template(work, rows):
    # Do not pre-approve even a white frame. Empty lists must be an explicit
    # observation by the inspecting agent, never the generated default.
    key = digest([rows, []])
    draft = work / "rosters" / (key + "-blank.json")
    item = {"ids": [r["index"] for r in rows], "subject": "", "remove": None,
            "tags": None, "keep": "", "sample": 1}
    doc = {"inventory": key, "groups": [item]}
    # Re-inspection must not clobber an agent's handwritten scene notes.
    try:
        save_json(draft, doc)
    except FileExistsError:
        expected = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        if draft.is_symlink() or not draft.is_file() or draft.stat().st_size != len(expected) or draft.read_bytes() != expected:
            draft = draft.with_name(key + "-" + secrets.token_hex(5) + "-blank.json")
            save_json(draft, doc)
    return {"brief_template": str(draft), "inventory_id": key,
            "brief_help": "先看完编号联系表，细节不清看原片。另存 --brief，按相同主体、外物和标位分组。"
                          "填具体 subject、remove（外物数组）、tags（含无字缝标、铭牌的数组）、keep 和组内代表 sample 编号。"
                          "已确认没有才填 []。clean 有标须写原图标位 zones。不要用商品、杂物等泛称。每个编号恰好一次。"}


def _text(value, field):
    if (not isinstance(value, str) or not value.strip() or len(value) > 500
            or any(ord(c) < 32 for c in value)):
        raise ValueError(f"请按原片填写简短的 {field}。")
    value = value.strip()
    if value.casefold().strip("。 .") in {
            "商品", "原物", "原图", "主体", "产品", "原商品", "原主体", "同上", "无", "待填", "待确认",
            "标签", "吊牌", "背景", "杂物", "道具", "外物", "其它", "其他", "所有外物", "所有杂物",
            "背景和杂物", "不相关物品", "product", "object", "original product", "props", "background",
            "auto", "none", "null", "todo", "n/a", "unknown", "-", "?"}:
        raise ValueError(f"{field} 过于笼统。请写具体物件与位置，确实未见外物或标签用空数组。")
    return value


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("分组文件含有重复字段，请核对后再处理。")
    return fields


def assign(path, rows, standard):
    """All positions including local copies must be accounted for exactly once."""
    doc = json.loads(secure_bytes(Path(path).expanduser()).decode("utf-8-sig"), object_pairs_hook=_unique)
    if (not isinstance(doc, dict) or set(doc) != {"inventory", "groups"}
            or doc["inventory"] != digest([rows, []]) or not isinstance(doc["groups"], list)):
        raise ValueError("分组与本次原片、顺序或内容不符。请重新核对 inspect 的清单。")
    assigned, by_content = {}, {}
    for group_no, group in enumerate(doc["groups"], 1):
        if (not isinstance(group, dict) or set(group) - {
                "ids", "subject", "remove", "tags", "keep", "sample", "fringe", "zones", "extra"}):
            raise ValueError("分组字段不明，请对照 --brief 模板。")
        ids = group.get("ids")
        if (not isinstance(ids, list) or not ids
                or any(type(i) is not int or i < 1 or i > len(rows) for i in ids)):
            raise ValueError("请用清单中的正整数编号填写 ids。")
        pilot = group.get("sample", ids[0])
        if type(pilot) is not int or pilot not in ids:
            raise ValueError("sample 必须是本组内最能代表外物、标签风险的原片编号。")
        for field in ("remove", "tags"):
            if not isinstance(group.get(field), list):
                raise ValueError(f"请目检每组并填写 {field} 数组。确认没有才写 []。")
        subject, keep = (_text(group.get(k), k) for k in ("subject", "keep"))
        props = [_text(v, "remove") for v in group["remove"]]
        tags = [_text(v, "tags") for v in group["tags"]]
        if standard == "clean" and not tags and any(
                t in v.casefold() for v in props for t in ("标牌", "铭牌", "标签", "金标", "吊牌", "布标",
                                                         "洗标", "织标", "缝标", "牌子", "label", "tag", "plaque")):
            raise ValueError("已发现的标签、标牌请写入 tags，避免漏掉局部检查。")
        extras = {k: _text(group[k], k) for k in ("fringe", "zones", "extra") if k in group}
        if tags and standard == "clean" and not extras.get("zones"):
            raise ValueError("发现标签或铭牌，请在分组的 zones 写全原图标位，以便逐处放大核对。" + regions.HELP)
        if extras.get("zones"):
            regions.parse(extras["zones"])
        for i in ids:
            if i in assigned:
                raise ValueError(f"第 {i} 项重复分组。")
            key = rows[i - 1]["sha256"]
            if by_content.setdefault(key, group_no) != group_no:
                raise ValueError("相同原片不得分进多个组。保留所有位置，只生成一次。")
            assigned[i] = {"group": group_no, "sample": pilot == i, "subject": subject, "keep": keep,
                           "props": props, "tags": tags, **extras}
    missing = [r["index"] for r in rows if r["index"] not in assigned]
    if missing:
        raise ValueError(f"原图分组有遗漏，未提交。缺少编号 {missing[:30]}。")
    return assigned


def repairs(out, rows, work):
    import delivery

    out = out.expanduser().resolve()
    report = delivery.review(out, work)
    rejected = {r["source"]: r for r in report["rejected"]}
    result = {}
    for row in rows:
        prior = rejected.get(row["path"])
        if not prior or prior["source_sha256"] != row["sha256"] or not prior["reason"].strip():
            raise ValueError("只可选择原验收中明确登记不合格、给出具体原因且内容不变的原图。"
                             "合格项保留，待查项先核实，不可整批重做。")
        result[row["index"]] = prior
    return result
