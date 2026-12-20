#!/usr/bin/env python3
"""Offline queue for a folder of SKU candidates. Does not submit or approve images."""

import argparse
import csv
from pathlib import Path
from runtime import inspect, relative
from artwork import Issue, credits, probe, read_small, save, show


def classify(buf, desc):
    meta = inspect(buf)
    if meta["uniform"]:
        return "inspect"
    if meta["low"] == 0 and meta["high"] >= 128:
        return (
            "alpha"
            if meta["clearBorder"] >= 4
            and meta["clearPixels"] >= max(4, meta["width"] * meta["height"] * 0.003)
            else "inspect"
        )
    if (
        meta["low"] < 255
        or meta["mode"] == "CMYK"
        or max(meta["width"], meta["height"]) > 4096
        or len(buf) > 10000000
    ):
        return "inspect"
    return "white-check" if meta["borderWhite"] else "photo"


def inventory(root, out):
    root, out = root.resolve(), out.resolve()
    if not root.is_dir() or out == root or root in out.parents:
        raise Issue("Choose an existing source directory and a new output directory outside it.")
    if out.exists():
        raise Issue("Use a new inventory directory.")
    rows, cache = [], {}
    ignored = 0
    for path in sorted(root.rglob("*")):
        if (
            path.is_symlink()
            or not path.is_file()
            or any(n.startswith(".") for n in path.relative_to(root).parts)
        ):
            continue
        if root not in path.resolve().parents:
            raise Issue("File outside the supplied source directory.")
        rel = relative(path, out)
        if rel[:1] in "=+-@" or rel[:1].isspace():
            rel = "./" + rel
        if any(ord(c) < 32 for c in rel) or path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            ignored += 1
            continue
        try:
            buf = read_small(path, 50000000)
            desc = probe(buf)
            key = desc["sha256"]
            duplicate = key in cache
            if not duplicate:
                cache[key] = (classify(buf, desc), rel)
            kind, first = cache[key]
            rows.append([rel, kind, key, first if duplicate else "", desc["width"], desc["height"]])
        except (Issue, OSError):
            rows.append([rel, "invalid", "", "", "", ""])
    counts = {k: 0 for k in ("alpha", "white-check", "photo", "inspect")}
    for kind, _ in cache.values():
        counts[kind] += 1
    report = {
        "network": False,
        "rows": len(rows),
        "unique_decoded": len(cache),
        "duplicate_rows": sum(bool(r[3]) for r in rows),
        "invalid": sum(r[1] == "invalid" for r in rows),
        "ignored_other_files": ignored,
        "unique_by_kind": counts,
        "if_photo_only_cutout": credits(counts["photo"]),
        "review_required": True,
    }
    out.mkdir(mode=0o700, parents=True)

    def write(name, output):
        with (out / name).open("x", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows(output)

    write("inventory.csv", [["source", "kind", "sha256", "duplicate_of", "width", "height"], *rows])
    for kind, route in [("alpha", "local"), ("photo", "cutout")]:
        if counts[kind]:
            write(
                kind + "-draft.csv",
                [["source", "route", "mask", "sku", "slot"]]
                + [[r[0], route, "", "", ""] for r in rows if r[1] == kind],
            )
    save(out / "summary.json", report)
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        show(inventory(args.folder, args.out))
    except (Issue, OSError) as exc:
        p.error(str(exc) if isinstance(exc, Issue) else type(exc).__name__)
