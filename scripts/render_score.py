"""Numeric comparison of a render with a reference picture. A model's opinion is never the pass bit.

Needs only Pillow. Pictures are compared at up to 512 px on the long side, so noise matters less than shape,
colour and light. The result says where the pictures differ, not only by how much.
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageStat

MAX_SIDE = 512
BLOCK = 8
THRESHOLDS = {
    "draft": {"psnr": 20.0, "ssim": 0.80, "color": 0.12},
    "review": {"psnr": 28.0, "ssim": 0.90, "color": 0.06},
    "delivery": {"psnr": 32.0, "ssim": 0.95, "color": 0.03},
}
_COLUMNS = ("left", "center", "right")
_ROWS = ("top", "middle", "bottom")


def _load_pair(ref_path: str, render_path: str) -> tuple[Image.Image, Image.Image]:
    ref = Image.open(ref_path).convert("RGB")
    render = Image.open(render_path).convert("RGB")
    if abs(ref.width / ref.height - render.width / render.height) > 0.02:
        raise ValueError(
            f"shape mismatch: the reference is {ref.width}x{ref.height} and the render is {render.width}x{render.height}. "
            f"Set scene.render_settings resolution_x/resolution_y to the reference's shape and render again")
    scale = min(1.0, MAX_SIDE / max(ref.size))
    size = (max(BLOCK, round(ref.width * scale)), max(BLOCK, round(ref.height * scale)))
    return ref.resize(size, Image.Resampling.BOX), render.resize(size, Image.Resampling.BOX)


def _block_ssim(a: Image.Image, b: Image.Image) -> float:
    """Mean SSIM of luma over half-overlapping 8x8 windows."""
    width, height = a.size
    pa, pb = list(a.convert("L").getdata()), list(b.convert("L").getdata())
    c1, c2, total, count = (0.01 * 255) ** 2, (0.03 * 255) ** 2, 0.0, 0
    n = BLOCK * BLOCK
    for y in range(0, height - BLOCK + 1, BLOCK // 2):
        for x in range(0, width - BLOCK + 1, BLOCK // 2):
            va, vb = [], []
            for row in range(y, y + BLOCK):
                start = row * width + x
                va += pa[start:start + BLOCK]
                vb += pb[start:start + BLOCK]
            ma, mb = sum(va) / n, sum(vb) / n
            saa = sum(v * v for v in va) / n - ma * ma
            sbb = sum(v * v for v in vb) / n - mb * mb
            sab = sum(p * q for p, q in zip(va, vb)) / n - ma * mb
            total += ((2 * ma * mb + c1) * (2 * sab + c2)) / ((ma * ma + mb * mb + c1) * (saa + sbb + c2))
            count += 1
    return total / max(count, 1)


def _mse(a: Image.Image, b: Image.Image) -> float:
    from PIL import ImageChops
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).sum2) / (a.width * a.height * 3 * 255 * 255)


def _regions(ref: Image.Image, render: Image.Image) -> list[dict]:
    """The nine-part grid, furthest from the reference first."""
    rows = []
    for j, row in enumerate(_ROWS):
        for i, column in enumerate(_COLUMNS):
            box = (ref.width * i // 3, ref.height * j // 3, ref.width * (i + 1) // 3, ref.height * (j + 1) // 3)
            a, b = ref.crop(box), render.crop(box)
            want, got = ImageStat.Stat(a).mean, ImageStat.Stat(b).mean
            rows.append({"region": f"{row} {column}", "error": round(math.sqrt(_mse(a, b)), 4),
                         "reference_rgb": [round(v) for v in want], "render_rgb": [round(v) for v in got]})
    return sorted(rows, key=lambda item: -item["error"])


def score_tiered(ref_path: str, render_path: str, tier: str = "review") -> dict:
    if tier not in THRESHOLDS:
        raise ValueError(f"Unknown tier '{tier}'. Use one of {', '.join(THRESHOLDS)}.")
    for label, path in (("reference", ref_path), ("render", render_path)):
        if not Path(path).is_file():
            return {"passed": False, "tier": tier, "error": f"{label} image not found: {path}"}
    try:
        ref, render = _load_pair(str(ref_path), str(render_path))
    except (ValueError, OSError) as exc:
        return {"passed": False, "tier": tier, "error": str(exc)}
    limits = THRESHOLDS[tier]
    mse = _mse(ref, render)
    psnr = 99.0 if mse <= 0 else min(99.0, -10 * math.log10(mse))
    ssim = _block_ssim(ref, render)
    want, got = ImageStat.Stat(ref).mean, ImageStat.Stat(render).mean
    luma = lambda rgb: 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    color = math.sqrt(sum((p - q) ** 2 for p, q in zip(want, got)) / 3) / 255
    checks = {"psnr_passed": psnr >= limits["psnr"], "ssim_passed": ssim >= limits["ssim"],
              "color_passed": color <= limits["color"]}
    return {
        "passed": all(checks.values()), "tier": tier, "limits": limits, "compared_at": list(ref.size),
        "psnr": round(psnr, 2), "ssim": round(ssim, 4), "color_difference": round(color, 4), **checks,
        "brightness_ratio": round(luma(got) / max(luma(want), 1e-6), 3),
        "furthest_regions": _regions(ref, render)[:3],
    }


def motion_between(first: str, second: str) -> float:
    """How much changes from one frame to the next, 0 (identical) to 1."""
    a, b = _load_pair(first, second)
    return math.sqrt(_mse(a, b))
