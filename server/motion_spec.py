"""Compile motion_spec JSON to animation.keyframe calls."""
from __future__ import annotations

_CHANNELS = {"location": "location", "rotation": "rotation_euler", "scale": "scale"}


def compile_motion_spec(spec: dict, object_name: str) -> list[dict]:
    """One animation.keyframe call for each channel of each row, in that capability's own argument names."""
    ops = []
    for index, row in enumerate((spec or {}).get("keyframes") or []):
        extra = sorted(set(row) - {"frame", *_CHANNELS})
        channels = [name for name in _CHANNELS if name in row]
        if extra or not channels or "frame" not in row:
            raise ValueError(
                f"motion_spec.keyframes[{index}] needs 'frame' and at least one of location, rotation, scale"
                + (f"; it has unknown {extra}" if extra else "") + ". No keyframes were set.")
        for name in channels:
            ops.append({"object_name": object_name, "frame": int(row["frame"]),
                        "property": _CHANNELS[name], "value": list(row[name])})
    return ops
