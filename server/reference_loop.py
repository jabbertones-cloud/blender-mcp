"""Process-local reference loop. VLM is never the pass bit."""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional

_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".mpg", ".mpeg"}

_REF: Dict[str, Any] = {"paths": {}, "tier": "review", "camera": None}

_score_impl: Optional[Callable[..., dict]] = None


def reset() -> None:
    _REF.clear()
    _REF.update({"paths": {}, "tier": "review", "camera": None})


def get_state() -> dict:
    return {
        "paths": dict(_REF.get("paths") or {}),
        "tier": _REF.get("tier") or "review",
        "camera": _REF.get("camera"),
    }


def attach(args: dict) -> dict:
    path = str(args.get("path") or "")
    role = str(args.get("role") or "front")
    _REF.setdefault("paths", {})
    if path:
        _REF["paths"][role] = path
    _REF["tier"] = str(args.get("tier") or "review")
    lower = path.lower()
    is_video = any(lower.endswith(ext) for ext in _VIDEO_EXT)
    if path and not is_video:
        _REF["camera"] = "implied"
    elif is_video:
        _REF["camera"] = None
    return get_state()


def still_path() -> str:
    paths = _REF.get("paths") or {}
    for role in ("front", "three_quarter", "detail"):
        if paths.get(role):
            return str(paths[role])
    for key, value in paths.items():
        if key != "motion_plate" and value:
            return str(value)
    return ""


def set_camera(status: str) -> None:
    _REF["camera"] = status


def score_render(ref_path: str, render_path: str, tier: str = "review") -> dict:
    if _score_impl is not None:
        return _score_impl(ref_path, render_path, tier=tier)
    return _score_module().score_tiered(ref_path, render_path, tier=tier)


def _score_module():
    from scripts import render_score
    return render_score


def score_sequence(reference_frames: List[str], frame_paths: List[str], tier: str = "review") -> dict:
    """Pair frames one to one. Comparing a whole animation with one still would reward an animation that never moves."""
    if len(reference_frames) != len(frame_paths):
        return {"passed": False, "frames": [], "worst": None, "error": (
            f"Got {len(frame_paths)} rendered and {len(reference_frames)} reference frames. Pass one reference frame for "
            f"each rendered frame, in the same order. For a video reference, extract its frames first.")}
    cap = 12 if tier == "draft" else 25 if tier == "review" else 40
    step = max(1, math.ceil(len(frame_paths) / cap))
    pairs = list(zip(reference_frames, frame_paths))[::step]
    frames = [{"index": i * step, **score_render(ref, path, tier=tier)} for i, (ref, path) in enumerate(pairs)]
    broken = next((row for row in frames if row.get("error")), None)
    if broken:
        return {"passed": False, "frames": frames, "worst": broken, "error": broken["error"]}
    module = _score_module()
    want = [module.motion_between(a[0], b[0]) for a, b in zip(pairs, pairs[1:])]
    got = [module.motion_between(a[1], b[1]) for a, b in zip(pairs, pairs[1:])]
    ratio = (sum(got) / sum(want)) if sum(want) > 1e-6 else (1.0 if sum(got) <= 1e-6 else float("inf"))
    motion_passed = 0.7 <= ratio <= 1.4
    worst = min(frames, key=lambda row: (bool(row["passed"]), row["psnr"]))
    return {
        "passed": motion_passed and all(row["passed"] for row in frames),
        "worst": worst,
        "mean_psnr": round(sum(row["psnr"] for row in frames) / len(frames), 2),
        "motion_ratio": round(min(ratio, 99.0), 3),
        "motion_passed": motion_passed,
        "motion_note": None if motion_passed else (
            "The render barely moves compared with the reference: check that keyframes exist and the frame range covers them."
            if ratio < 0.7 else "The render moves much more than the reference: check distances, speed and frame range."),
        "frames": [{key: row[key] for key in ("index", "psnr", "ssim", "passed")} for row in frames],
        "sampled": len(frames),
    }


def correct(metrics: dict) -> dict:
    """Name the next thing to change and the capability that changes it, from what was measured."""
    metrics = metrics or {}
    if metrics.get("passed"):
        return {"next_key": None, "reason": "pass", "metrics": metrics}
    if not {"brightness_ratio", "color_passed", "ssim_passed"} <= set(metrics):
        return {"next_key": "workflow.reference_score", "reason": "unmeasured",
                "advice": "Pass the 'metrics' object that workflow.reference_score returned.", "metrics": metrics}
    if metrics.get("psnr", 99) < 28 and not metrics.get("fitted"):
        return {"next_key": "workflow.reference_fit", "reason": "numbers", "metrics": metrics,
                "advice": "If every main shape is in the scene, let the search find the camera, lamps and colours instead of guessing them. "
                          "If a shape is missing, add it first."}
    where = ", ".join(row["region"] for row in metrics.get("furthest_regions") or [])
    ratio = metrics["brightness_ratio"]
    if not 0.85 <= ratio <= 1.18:
        return {"next_key": "scene.world", "reason": "brightness", "metrics": metrics,
                "advice": f"The render is {ratio}x as bright as the reference. Fix light before anything else: "
                          f"world strength here, or lamp energy."}
    if not metrics["ssim_passed"]:
        return {"next_key": "scene.camera", "reason": "shape", "metrics": metrics,
                "advice": f"Shapes do not line up, most in: {where}. Match the camera position and lens first, "
                          f"then object positions with scene.modify_object."}
    return {"next_key": "scene.set_material", "reason": "color", "metrics": metrics,
            "advice": f"Shapes line up but colours differ, most in: {where}. Compare reference_rgb with render_rgb there."}


def camera_solve(args: dict | None = None) -> dict:
    plate = str((args or {}).get("path") or get_state()["paths"].get("motion_plate") or "")
    if any(plate.lower().endswith(ext) for ext in _VIDEO_EXT):
        return {"status": "unsupported", "blocking_reason": "libmv_required", "camera": None}
    return {"status": "unsupported", "blocking_reason": "still_unsolved", "camera": None}
