"""Link named source regions to actual detail comparisons without guessing object identities."""

POSITIONS = (
    "top-left", "top", "top-right",
    "left", "center", "right",
    "bottom-left", "bottom", "bottom-right",
)
HELP = "需逐处放大核对的原图九宫格区域，用逗号分隔。可选 " + ", ".join(POSITIONS)


def parse(value):
    if value is None or value == "":
        return []
    names = [name.strip().lower() for name in value.split(",")]
    if any(name not in POSITIONS for name in names):
        raise ValueError(HELP)
    return list(dict.fromkeys(names))


def outstanding(item, regions):
    """A zoom belongs to the cell containing the center of its source crop."""
    required = item.get("zones", [])
    if not required:
        return []
    width, height = item["source_size"]
    seen = set()
    for region in regions:
        x, y, w, h = map(int, region["source_box"].split(","))
        col = ((2 * x + w) * 3) // (2 * width)
        row = ((2 * y + h) * 3) // (2 * height)
        seen.add(POSITIONS[row * 3 + col])
    return [name for name in required if name not in seen]
