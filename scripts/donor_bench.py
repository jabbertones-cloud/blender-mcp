"""Baseline against donor on the same measure, as the Lego gate reads it: the last line is JSON.

    python scripts/donor_bench.py metals
    python scripts/donor_bench.py score
    python scripts/donor_bench.py camera     # with bpy and requirements.txt installed
"""
import json
from pathlib import Path
import sys
import tempfile

# Linear sRGB reflectance from measured n and k (refractiveindex.info; mean of Johnson, McPeak and Olmon, Babar or Rakic), D65.
TRUTH = {"Gold": (1.044, 0.762, 0.347), "Copper": (1.018, 0.657, 0.535), "Chromium": (0.596, 0.603, 0.604), "Aluminum": (0.907, 0.916, 0.922)}
BEFORE = {"Gold": (1.0, 0.84, 0.0), "Copper": (0.96, 0.63, 0.48), "Chromium": (0.77, 0.78, 0.78), "Aluminum": (0.92, 0.92, 0.92)}


def metals():
    table = json.loads((Path(__file__).resolve().parents[1] / "config" / "measured-materials.json").read_text())["materials"]
    apart = lambda values: sum(sum((min(a, 1) - min(b, 1)) ** 2 for a, b in zip(values[m], TRUTH[m])) ** 0.5 for m in TRUTH) / len(TRUTH)
    return {"metric": "mean distance from measured metal colours", "baseline": round(apart(BEFORE), 4),
            "candidate": round(apart({m: table[m]["color"][:3] for m in TRUTH}), 4), "direction": "lower"}


def score():
    """Two wrong copies of a red ball: one in grey, one in a green of the same brightness. The old score saw brightness only and passed both (63 dB and up, SSIM 1.000)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PIL import Image, ImageDraw
    from scripts.render_score import score_tiered
    with tempfile.TemporaryDirectory() as folder:
        for name, color in (("red", (200, 40, 40)), ("grey", (74, 74, 74)), ("green", (40, 88, 40))):
            picture = Image.new("RGB", (256, 256), (235, 235, 235))
            ImageDraw.Draw(picture).ellipse((48, 48, 208, 208), fill=color)
            picture.save(f"{folder}/{name}.png")
        passed = sum(score_tiered(f"{folder}/red.png", f"{folder}/{name}.png")["passed"] for name in ("grey", "green"))
    return {"metric": "wrong colours accepted as a perfect copy, out of 2", "baseline": 2, "candidate": passed, "direction": "lower"}


def camera():
    """The old step was blocked in Blender without a window and never built a camera, so it scores 0 frames."""
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
    from live_checks import film_with_a_known_camera
    from server.camera_solve import solve
    with tempfile.TemporaryDirectory() as folder:
        film_with_a_known_camera(f"{folder}/clip.mp4", f"{folder}/still.mp4", 20)
        found = solve(f"{folder}/clip.mp4", 2.0)
    close = abs(found.get("lens_mm", 0) - 32) < 1  # filmed at 32 mm
    return {"metric": "frames of a 20 frame clip with their camera found, lens within 1 mm", "baseline": 0, "candidate": len(found["keys"]) if close else 0, "direction": "higher"}


if __name__ == "__main__":
    result = {"metals": metals, "score": score, "camera": camera}[sys.argv[1]]()
    print(json.dumps(result), flush=True)
