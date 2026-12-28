"""The camera of a video clip: where it stood, where it looked and its lens, for every frame.

COLMAP (pycolmap, BSD-3-Clause) does the work, on frames cut by ffmpeg (imageio-ffmpeg, BSD-2-Clause). This file only turns
COLMAP's answer the right way up for Blender. A clip says nothing about size, so the camera's height above the ground sets the scale.
"""
from __future__ import annotations

import math
from pathlib import Path
import subprocess
import tempfile

MOST_FRAMES = 150  # more views of the same thing cost time and add little


def _upright(right, up, look):
    """Rows that turn COLMAP's world so that horizons are level and the first view looks along +Y."""
    import numpy as np
    level = right.T @ right + 0.01 * len(right) * np.eye(3)
    z = np.linalg.solve(level, up.mean(0))
    z /= np.linalg.norm(z)
    y = look[0] - look[0].dot(z) * z
    if np.linalg.norm(y) < 1e-3:  # straight down
        y = up[0] - up[0].dot(z) * z
    y /= np.linalg.norm(y)
    return np.stack([np.cross(y, z), y, z])


def _floor(points, near: float):
    """The floor as (up, a point on it): a nearly level plane that holds a tenth of the points and has hardly any below it. None if the clip shows no such thing."""
    import numpy as np
    pick, best = np.random.default_rng(0), None
    for a, b, c in points[pick.integers(0, len(points), (3000, 3))]:
        up = np.cross(b - a, c - a)
        size = np.linalg.norm(up)
        if size < 1e-9 or abs(up[2]) < 0.94 * size:  # more than 20 degrees from level is a wall or a roof
            continue
        above = (points - a) @ (up / math.copysign(size, up[2]))
        on = abs(above) < near
        if on.sum() > (0.1 * len(points) if best is None else best.sum()) and (above < -near).sum() < 0.03 * len(points):
            best = on
    if best is None:
        return None
    middle = points[best].mean(0)
    up = np.linalg.svd(points[best] - middle, full_matrices=False)[2][2]
    return math.copysign(1, up[2]) * up, middle


def solve(path: str, camera_height: float = 1.6) -> dict:
    try:
        import imageio_ffmpeg
        import numpy as np
        import pycolmap
    except ImportError as exc:
        return {"error": f"The MCP server's Python lacks {exc.name}. Run ./setup.sh, or pip install -r requirements.txt."}
    count, seconds = imageio_ffmpeg.count_frames_and_secs(path)
    reader = imageio_ffmpeg.read_frames(path)
    facts = next(reader)
    reader.close()
    step = max(1, math.ceil(count / MOST_FRAMES))
    with tempfile.TemporaryDirectory(prefix="openclaw_solve_") as folder:
        frames, database = Path(folder) / "frames", Path(folder) / "colmap.db"
        frames.mkdir()
        cut = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", path, "-vf", f"select=not(mod(n\\,{step}))", "-fps_mode", "passthrough",
                              "-q:v", "2", str(frames / "%06d.jpg")], capture_output=True, text=True)
        if cut.returncode:
            return {"error": f"ffmpeg cannot read the clip: {cut.stderr.strip()[-300:]}"}
        pycolmap.logging.minloglevel = 3
        pycolmap.set_random_seed(0)
        pycolmap.extract_features(database, frames, camera_mode=pycolmap.CameraMode.SINGLE)
        pycolmap.match_sequential(database, pairing_options=pycolmap.SequentialPairingOptions(overlap=40))  # far-apart views pin the lens down
        models = pycolmap.incremental_mapping(database, frames, folder)
        used = len(list(frames.iterdir()))
        model = max(models.values(), key=lambda m: m.num_reg_images(), default=None) if models else None
        if model is None or model.num_reg_images() < max(3, 0.5 * used):
            return {"error": f"No camera found: {model.num_reg_images() if model else 0} of {used} frames fit together. It needs a camera that travels, not one that only "
                             "turns or stands still, and things with detail that stay put. For a still camera, match the first frame with scene.camera instead."}
        settle = pycolmap.BundleAdjustmentOptions()
        settle.print_summary = False
        settle.ceres.loss_function_type, settle.ceres.loss_function_scale = pycolmap.LossFunctionType.CAUCHY, 0.5
        pycolmap.bundle_adjustment(model, settle)  # the mapper stops early and can leave single frames off their path
        images = sorted((i for i in model.images.values() if i.has_pose), key=lambda i: i.name)
        poses = [i.cam_from_world() for i in images]
        turn = np.stack([p.rotation.matrix() for p in poses])  # rows: right, down, ahead
        place = np.stack([-r.T @ p.translation for r, p in zip(turn, poses)])
        points = np.stack([p.xyz for p in model.points3D.values() if p.track.length() >= 3 and p.error < 2])
        lens = next(iter(model.cameras.values()))
        error = model.compute_mean_reprojection_error()
    world = _upright(turn[:, 0], -turn[:, 1], turn[:, 2])
    place, points = place @ world.T, points @ world.T
    away = np.median(np.linalg.norm(points - place.mean(0), axis=1))
    floor = _floor(points, 0.01 * away)
    if floor is not None:  # a floor says better which way is up than the camera does
        up, spot = floor
        ahead = np.array([0, 1, 0]) - up[1] * up
        ahead /= np.linalg.norm(ahead)
        level = np.stack([np.cross(ahead, up), ahead, up])
        world, place, points, ground = level @ world, place @ level.T, points @ level.T, up @ spot
    else:
        ground = np.percentile(points[:, 2], 3)
    height = place[:, 2].mean() - ground
    scale = camera_height / height if height > 0.05 * away else 5.0 / away  # a view from below shows no ground: put things 5 m away
    origin = np.array([*np.median(points[:, :2], axis=0), ground])
    axes = turn @ world.T
    keys = []
    for image, spot, axis in zip(images, (place - origin) * scale, axes):
        keys.append({"frame": (int(image.name[:-4]) - 1) * step + 1, "location": spot.tolist(), "axes": [axis[0].tolist(), (-axis[1]).tolist(), (-axis[2]).tolist()]})
    points = (points - origin) * scale
    points = points[:: max(1, len(points) // 3000)]
    return {"keys": keys, "points": points.round(4).tolist(), "lens_mm": round(36.0 * lens.mean_focal_length() / lens.width, 3), "size": list(facts["source_size"]),
            "fps": facts["fps"], "frames": count, "tried": used, "floor": floor is not None, "error_px": round(float(error), 3)}
