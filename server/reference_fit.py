"""Fit the scene to the attached reference by numeric search. Blender does the search; this decides how long, scores it
with the same measure as workflow.reference_score, and draws the comparison. No model tokens are spent while it runs."""
from __future__ import annotations

import base64
import io
import os
import tempfile
import time

from server import reference_loop

SCHEMAS = {
    "workflow.reference_fit": {"type": "object", "properties": {
        "reference": {"type": "string", "description": "Picture to match. Default: the still attached with workflow.reference_attach."},
        "what": {"type": "array", "minItems": 1, "items": {"type": "string", "enum": ["camera", "lights", "world", "materials", "objects", "color"]},
                 "description": "Which numbers may change. Default: all of them. 'color' is the view transform and look."},
        "keep": {"type": "array", "items": {"type": "string"}, "description": "Objects, lights or materials to leave exactly as they are."},
        "paths": {"type": "array", "items": {"type": "string"}, "description": "Extra numbers to fit, as Blender data paths, e.g. objects[\"Cube\"].modifiers[\"Bevel\"].width."},
        "ignore": {"type": "array", "items": {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 4, "maxItems": 4},
                   "description": "Parts of the reference that are not in the scene, such as a caption bar or logo: [left, top, right, bottom] as fractions, e.g. [0, 0.94, 1, 1]."},
        "max_seconds": {"type": "number", "minimum": 5, "maximum": 1800, "default": 120},
        "resume": {"type": "boolean", "default": False, "description": "Carry on with the last fit, which ran out of time."},
        "undo": {"type": "boolean", "default": False, "description": "Put back every number the last fit changed."}},
        "additionalProperties": False},
    "workflow.reference_fit_motion": {"type": "object", "properties": {
        "animate": {"type": "array", "minItems": 1, "items": {"type": "string"},
                    "description": "What moves: object or light names, 'camera', 'Rig:Bone', or data paths such as objects[\"Cube\"].scale."},
        "frames": {"type": "array", "minItems": 2, "items": {"type": "string"}, "description": "Reference frames in order. Or pass video."},
        "video": {"type": "string", "description": "Reference video file. Its frames are cut out first."},
        "frame_start": {"type": "integer", "default": 1, "description": "Scene frame that shows the first reference frame."},
        "frame_step": {"type": "integer", "minimum": 1, "default": 1, "description": "Scene frames from one reference frame to the next. For a video, every Nth frame is used."},
        "every_frame": {"type": "boolean", "default": False, "description": "Key every frame instead of only where a straight line would miss."},
        "ignore": {"type": "array", "items": {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 4, "maxItems": 4},
                   "description": "Parts of the reference that are not in the scene, such as a caption bar or logo: [left, top, right, bottom] as fractions, e.g. [0, 0.94, 1, 1]."},
        "max_seconds": {"type": "number", "minimum": 5, "maximum": 3600, "default": 180},
        "resume": {"type": "boolean", "default": False, "description": "Carry on with the last motion fit, which ran out of time."},
        "undo": {"type": "boolean", "default": False, "description": "Put back the motion the scene had before."}},
        "additionalProperties": False},
    "workflow.reference_frames": {"type": "object", "required": ["video"], "properties": {
        "video": {"type": "string", "description": "Video file to cut into pictures."},
        "first": {"type": "integer", "minimum": 1, "default": 1}, "every": {"type": "integer", "minimum": 1, "default": 1},
        "limit": {"type": "integer", "minimum": 1, "maximum": 600, "default": 120}, "folder": {"type": "string"}},
        "additionalProperties": False},
}
DESCRIPTIONS = {
    "workflow.reference_fit": "Copy a picture closely: after you block in the shapes, code searches camera, lamps, world, colours, object places and "
                              "view transform until the render matches the reference still. Returns scores before and after and a side-by-side picture. Never leaves the scene further off than it was.",
    "workflow.reference_fit_motion": "Copy an animation or video: with the first frame matched, code follows the moving objects, camera, lights or bones "
                                     "through the reference frames and writes keyframes. Returns a score for sampled frames and a strip to compare.",
    "workflow.reference_frames": "Cut a video into numbered reference frames and show them as one strip.",
}
_LAST: dict = {}


def _failed(result) -> bool:
    return not isinstance(result, dict) or bool(result.get("error"))


def _picture(rows, labels) -> dict:
    """Rows of equal pictures with a label over each column, as one image the caller can look at."""
    from PIL import Image, ImageDraw
    side = 380 if len(rows[0]) <= 3 else 190
    first = rows[0][0]
    size = (side, max(1, round(side * first.height / first.width)))
    sheet = Image.new("RGB", (len(rows[0]) * size[0], len(rows) * (size[1] + 14)), "white")
    draw = ImageDraw.Draw(sheet)
    for j, row in enumerate(rows):
        for i, picture in enumerate(row):
            draw.text((i * size[0] + 4, j * (size[1] + 14) + 1), labels[j][i], fill="black")
            sheet.paste(picture.resize(size), (i * size[0], j * (size[1] + 14) + 14))
    buffer = io.BytesIO()
    sheet.save(buffer, "PNG")
    return {"base64": base64.b64encode(buffer.getvalue()).decode("ascii")}


def _open(path):
    from PIL import Image
    return Image.open(path).convert("RGB")


def _clear(path, ignore):
    """The picture with the ignored parts in plain grey, so that they score the same on both sides."""
    if not ignore:
        return path
    picture = _open(path)
    for left, top, right, bottom in ignore:
        box = (round(left * picture.width), round(top * picture.height), round(right * picture.width), round(bottom * picture.height))
        if box[2] > box[0] and box[3] > box[1]:
            picture.paste((128, 128, 128), box)
    file = tempfile.NamedTemporaryFile(prefix="openclaw_part_", suffix=".png", delete=False)
    picture.save(file, "PNG")
    file.close()
    return file.name


def _difference(reference, render):
    from PIL import ImageChops
    render = render.resize(reference.size)
    return ImageChops.difference(reference, render).point(lambda v: min(255, v * 4))


def _followed(wanted: list, copies: list) -> list[float]:
    """How much of the reference's own movement the copy has, frame by frame: 1 is all of it, 0 is no better than a
    picture that never moves. Each clip is measured against its own average picture, so a floor that looks a little
    different in every frame does not count as bad movement."""
    from PIL import Image
    first = _open(wanted[0])
    size = tuple(max(8, round(v * 128 / max(first.size))) for v in first.size)

    def movement(paths):
        rows = [_open(p).resize(size, Image.Resampling.BOX).tobytes() for p in paths]
        average = [sum(values) / len(rows) for values in zip(*rows)]
        return [[v - m for v, m in zip(row, average)] for row in rows]
    refs, got = movement(wanted), movement(copies)
    moves = [sum(v * v for v in row) for row in refs]
    typical = max(sum(moves) / len(moves), 1.0)
    return [round(1 - sum((a - b) ** 2 for a, b in zip(ref, copy)) / max(move, 0.3 * typical), 3) for ref, copy, move in zip(refs, got, moves)]


def _short(metrics: dict) -> dict:
    return {k: metrics.get(k) for k in ("psnr", "ssim", "passed", "brightness_ratio") if k in metrics}


def _search(send_command, seconds: float) -> dict:
    until, last = time.time() + seconds, {"done": False, "stage": "starting", "renders": 0}
    while time.time() < until and not last["done"]:
        answer = send_command("fit_step", {"seconds": min(3.0, max(0.5, until - time.time()))})
        if _failed(answer):
            return answer
        last = answer
    return last


def execute(key: str, args: dict, send_command) -> dict:
    out = {"workflow": key}
    if args.get("undo"):
        answer = send_command("fit_finish", {"undo": True})
        return {**out, "status": "failed", "error": answer.get("error")} if _failed(answer) else {**out, "status": "ok", "restored": True}
    return {**out, **{"workflow.reference_fit": _still, "workflow.reference_fit_motion": _motion, "workflow.reference_frames": _frames}[key](args, send_command)}


def _still(args: dict, send_command) -> dict:
    tier = reference_loop.get_state().get("tier") or "review"
    if args.get("resume"):
        if _LAST.get("kind") != "still":
            return {"status": "failed", "error": "There is no unfinished fit to resume. Call it without resume."}
        reference, before = _LAST["reference"], _LAST["before"]
    else:
        reference = args.get("reference") or reference_loop.still_path()
        if not reference:
            return {"status": "failed", "error": "No reference picture. Pass reference, or attach a still with workflow.reference_attach first."}
        reference = os.path.abspath(os.path.expanduser(reference))
        started = send_command("fit_start", {"reference": reference, "ignore": args.get("ignore"), "what": args.get("what"), "keep": args.get("keep"), "paths": args.get("paths")})
        if _failed(started):
            return {"status": "failed", "error": started.get("error")}
        ignore = args.get("ignore") or []
        before = reference_loop.score_render(_clear(reference, ignore), _clear(started["render"], ignore), tier=tier)
        if before.get("error"):
            return {"status": "failed", "error": before["error"]}
        _LAST.clear()
        _LAST.update(kind="still", reference=reference, before=before, ignore=ignore)
    searched = _search(send_command, float(args.get("max_seconds", 120)))
    if _failed(searched):
        return {"status": "failed", "error": searched.get("error")}
    finished = send_command("fit_finish", {})
    if _failed(finished):
        return {"status": "failed", "error": finished.get("error")}
    seen, made = _clear(reference, _LAST["ignore"]), _clear(finished["render"], _LAST["ignore"])
    after = reference_loop.score_render(seen, made, tier=tier)
    worse = after["psnr"] < before["psnr"] - 0.2  # less is render noise
    if worse:
        send_command("fit_finish", {"undo": True})
        _LAST.clear()
    reference_loop.set_camera("implied")
    wanted, copy = _open(seen), _open(made)
    out = {"status": "ok" if not worse else "failed", "before": _short(before), "after": _short(after), "metrics": after, "finished": searched["done"],
           "renders": finished["renders"], "changed": {} if worse else finished["values"],
           "view": {"view_transform": finished["view_transform"], "look": finished["look"]}, "skipped": finished["skipped"],
           "comparison": _picture([[wanted, copy, _difference(wanted, copy)]], [["reference", "copy", "difference x4"]])}
    if worse:
        out["error"] = "The search found nothing closer, so the scene is as it was. The shapes are probably too far from the picture: check the camera side and what is missing."
    elif not searched["done"]:
        out["next"] = "It ran out of time while still improving. Call it again with resume true, or keep this result."
    elif not after.get("passed"):
        regions = ", ".join(row["region"] for row in after.get("furthest_regions") or [])
        out["next"] = (f"The numbers are fitted, so what is still off ({regions}) is something the scene does not have: a missing or wrong shape, a texture, or another lamp. "
                       "Look at the difference picture, add it, then fit again. A side that is lit in the reference and dark in the copy needs a lamp on that side.")
    return out


def _frames(args: dict, send_command) -> dict:
    cut = send_command("video_frames", {"path": args["video"], **{k: args[k] for k in ("first", "every", "limit", "folder") if k in args}})
    if _failed(cut):
        return {"status": "failed", "error": cut.get("error")}
    files = cut["frames"]
    shown = [files[round(i * (len(files) - 1) / 11)] for i in range(12)] if len(files) > 12 else files
    rows = [shown[i:i + 6] for i in range(0, len(shown), 6)]
    blank = _open(shown[0]).point(lambda _: 255)
    pictures = [[_open(p) for p in row] + [blank] * (len(rows[0]) - len(row)) for row in rows]
    labels = [[os.path.basename(p) for p in row] + [""] * (len(rows[0]) - len(row)) for row in rows]
    return {"status": "ok", **cut, "strip": _picture(pictures, labels),
            "next": "Block in the first frame, match it with workflow.reference_fit (reference = the first file), then call workflow.reference_fit_motion with these frames."}


def _motion(args: dict, send_command) -> dict:
    tier = reference_loop.get_state().get("tier") or "review"
    if args.get("resume"):
        if _LAST.get("kind") != "motion":
            return {"status": "failed", "error": "There is no unfinished motion fit to resume. Call it without resume."}
    else:
        if not args.get("animate"):
            return {"status": "failed", "error": "Say what moves in 'animate', e.g. ['Ball', 'camera']. Nothing was changed."}
        step, frames, fps = int(args.get("frame_step", 1)), args.get("frames"), None
        if args.get("video"):
            cut = send_command("video_frames", {"path": args["video"], "every": step, "limit": 600})
            if _failed(cut):
                return {"status": "failed", "error": cut.get("error")}
            frames, fps = cut["frames"], round(cut["fps"]) if cut.get("fps") else None
        if not frames:
            return {"status": "failed", "error": "Pass the reference as 'frames' or 'video'. Nothing was changed."}
        started = send_command("fit_motion_start", {"frames": frames, "ignore": args.get("ignore"), "animate": args["animate"], "frame_start": int(args.get("frame_start", 1)), "frame_step": step, "fps": fps})
        if _failed(started):
            return {"status": "failed", "error": started.get("error")}
        start = send_command("fit_frame", {"frame": int(args.get("frame_start", 1))})
        ignore = args.get("ignore") or []
        match = reference_loop.score_render(_clear(frames[0], ignore), _clear(start["render"], ignore), tier=tier) if start.get("render") else {}
        if match.get("psnr", 99) < 15:
            send_command("fit_finish", {"undo": True})
            wanted, copy = _open(frames[0]), _open(start["render"])
            return {"status": "failed", "error": f"The scene is far from the first reference frame ({match['psnr']} dB), so there is nothing to follow yet. Match '{frames[0]}' with "
                                                 "workflow.reference_fit first. Nothing was changed.", "frames": frames,
                    "comparison": _picture([[wanted, copy, _difference(wanted, copy)]], [["reference 1", "copy", "difference x4"]])}
        _LAST.clear()
        _LAST.update(kind="motion", frames=frames, first=int(args.get("frame_start", 1)), step=step, ignore=ignore)
    searched = _search(send_command, float(args.get("max_seconds", 180)))
    if _failed(searched):
        return {"status": "failed", "error": searched.get("error")}
    finished = send_command("fit_motion_finish", {"every_frame": bool(args.get("every_frame", False))})
    if _failed(finished):
        return {"status": "failed", "error": finished.get("error")}
    matched, frames = finished["matched"], _LAST["frames"]
    count = min(12, matched)
    picked = sorted({round(i * (matched - 1) / max(count - 1, 1)) for i in range(count)})
    folder, copies = tempfile.mkdtemp(prefix="openclaw_motion_"), []
    for i in picked:
        answer = send_command("fit_frame", {"frame": _LAST["first"] + i * _LAST["step"], "output_path": os.path.join(folder, f"copy_{i + 1:04d}.png")})
        if _failed(answer):
            return {"status": "failed", "error": answer.get("error")}
        copies.append(_clear(answer["render"], _LAST["ignore"]))
    wanted = [_clear(frames[i], _LAST["ignore"]) for i in picked]
    score = reference_loop.score_sequence(wanted, copies, tier=tier)
    if score.get("error"):
        return {"status": "failed", "error": score["error"]}
    followed = _followed(wanted, copies)
    show = sorted({round(i * (len(picked) - 1) / 5) for i in range(6)}) if len(picked) > 6 else range(len(picked))
    out = {"status": "ok", "matched_frames": matched, "reference_frames": len(frames), "finished": searched["done"], "keys": finished["keys"], "renders": finished["renders"],
           "score": {k: score.get(k) for k in ("mean_psnr", "motion_ratio", "motion_passed", "passed")}, "movement_followed": {"mean": round(sum(followed) / len(followed), 3), "worst": min(followed), "worst_frame": picked[followed.index(min(followed))] + 1,
                                "note": "1 means every mover is where the reference has it, 0 means no better than a still picture."},
           "worst_frame": {"frame": picked[score["worst"]["index"]] + 1, "psnr": score["worst"]["psnr"]},
           "frames": score["frames"],
           "comparison": _picture([[_open(wanted[i]) for i in show], [_open(copies[i]) for i in show]],
                                  [[f"reference {picked[i] + 1}" for i in show], [f"copy {picked[i] + 1}" for i in show]])}
    if not searched["done"]:
        out["next"] = f"It matched {matched} of {len(frames)} frames in the time given. Call it again with resume true for the rest."
    elif not score.get("passed") or min(followed) < 0.8:
        out["next"] = "Look at the strip: something else may move too (add it to 'animate'), or the first frame was not matched closely (run workflow.reference_fit on it first)."
    return out
