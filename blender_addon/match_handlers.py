"""Match a scene to a picture by measuring, not by guessing.

`light` and `color_management` set what no other command could: one lamp, and how colours become pixels.
The `fit_*` commands search for the numbers (camera, lamps, world, materials, object poses, and motion over time)
whose render is closest to a reference. Each search is a generator that pauses after every tiny render, so Blender
answers other commands between slices and the caller decides how long to look. The scene always holds the best
numbers found so far, and `fit_finish` with undo puts back the ones it started with.

Runs inside Blender only. Needs numpy, which Blender ships.
"""
from __future__ import annotations

import math
import os
import tempfile
import time

import bpy
from mathutils import Euler, Matrix, Vector

SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".tga")
GROUPS = ("camera", "lights", "world", "materials", "objects", "color")


# ── One lamp ─────────────────────────────────────────────────────────────────

_LIGHT_SIZE = {"POINT": ("shadow_soft_size",), "SPOT": ("shadow_soft_size",), "AREA": ("size",), "SUN": ()}


def _describe_light(obj):
    data = obj.data
    out = {"name": obj.name, "type": data.type.lower(), "energy": data.energy, "color": list(data.color),
           "location": list(obj.matrix_world.translation), "rotation": [math.degrees(a) for a in obj.matrix_world.to_euler()],
           "hidden": bool(obj.hide_render)}
    if data.type == "SUN":
        out["angle"] = math.degrees(data.angle)
    elif data.type == "AREA":
        out["size"] = data.size
        if data.shape in {"RECTANGLE", "ELLIPSE"}:
            out["size_y"] = data.size_y
    else:
        out["size"] = data.shadow_soft_size
    if data.type == "SPOT":
        out["spot_size"], out["spot_blend"] = math.degrees(data.spot_size), data.spot_blend
    return out


def handle_light(params):
    """List lamps, or create or change one. Everything is checked before anything is changed."""
    action = params.get("action", "set")
    scene = bpy.context.scene
    lamps = [o for o in scene.objects if o.type == "LIGHT"]
    if action == "list":
        return {"lights": [_describe_light(o) for o in lamps]}
    name, kind = params.get("name"), params.get("type")
    obj = scene.objects.get(name) if name else None
    if action == "set":
        if obj is None or obj.type != "LIGHT":
            return {"error": f"No light named '{name}'. Nothing was changed. Lights here: {[o.name for o in lamps] or 'none'}. "
                             "To add one, use action 'create' with a type."}
        final = (kind or obj.data.type).upper()
    elif action == "create":
        final = (kind or "").upper()
        if obj is not None:
            return {"error": f"'{name}' already exists. Nothing was changed. Use action 'set' to change it, or another name."}
    else:
        return {"error": f"Unknown action '{action}'. Use list, create or set."}
    if final not in _LIGHT_SIZE:
        return {"error": f"Pass type: point, sun, spot or area (got '{kind}'). Nothing was changed."}
    only = {"size": ("POINT", "SPOT", "AREA"), "size_y": ("AREA",), "angle": ("SUN",), "spot_size": ("SPOT",), "spot_blend": ("SPOT",)}
    for argument, kinds in only.items():
        if params.get(argument) is not None and final not in kinds:
            return {"error": f"A {final.lower()} light has no '{argument}' ({' and '.join(k.lower() for k in kinds)} only). Nothing was changed. "
                             + ("Softness of a sun is 'angle' in degrees." if final == "SUN" else "")}
    target = params.get("target")
    if isinstance(target, str):
        if scene.objects.get(target) is None:
            return {"error": f"No object named '{target}' to aim at. Nothing was changed."}
        aim = _center([scene.objects[target]])
    else:
        aim = Vector(target) if target is not None else None

    if obj is None:
        data = bpy.data.lights.new(name or final.title(), final)
        obj = bpy.data.objects.new(name or final.title(), data)
        scene.collection.objects.link(obj)
    data = obj.data
    if data.users > 1:
        data = obj.data = data.copy()
    if data.type != final:
        data.type = final
        data = obj.data
    if params.get("energy") is not None:
        data.energy = params["energy"]
    if params.get("color") is not None:
        data.color = params["color"][:3]
    if params.get("location") is not None:
        obj.location = params["location"]
    if params.get("rotation") is not None:
        obj.rotation_mode = "XYZ"
        obj.rotation_euler = [math.radians(v) for v in params["rotation"]]
    if params.get("size") is not None:
        setattr(data, _LIGHT_SIZE[final][0], params["size"])
    if params.get("size_y") is not None:
        data.shape = "RECTANGLE"
        data.size_y = params["size_y"]
    if params.get("angle") is not None:
        data.angle = math.radians(params["angle"])
    if params.get("spot_size") is not None:
        data.spot_size = math.radians(params["spot_size"])
    if params.get("spot_blend") is not None:
        data.spot_blend = params["spot_blend"]
    if params.get("hidden") is not None:
        obj.hide_render = obj.hide_viewport = bool(params["hidden"])
    bpy.context.view_layer.update()
    if aim is not None:
        direction = aim - obj.matrix_world.translation
        if direction.length > 1e-6:
            obj.rotation_mode = "XYZ"
            obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
            bpy.context.view_layer.update()
    return {"action": action, "light": _describe_light(obj)}


# ── How colours become pixels ────────────────────────────────────────────────

def _choices(owner, attribute):
    """Names Blender accepts here. The list depends on the colour configuration, so ask Blender instead of keeping a copy."""
    current = getattr(owner, attribute)
    try:
        setattr(owner, attribute, "\x00")
    except TypeError as exc:
        text = str(exc)
        inside = text[text.find("(", text.find("not found")) + 1:text.rfind(")")]
        return [part.strip().strip("'\"") for part in inside.split("',") if part.strip().strip("'\"")]
    setattr(owner, attribute, current)
    return [current]


def handle_color_management(params):
    """Set the view transform, look, exposure and gamma, or just report them when nothing is passed."""
    scene = bpy.context.scene
    view, display = scene.view_settings, scene.display_settings
    before = (display.display_device, view.view_transform, view.look, view.exposure, view.gamma)
    try:
        if params.get("display_device") is not None:
            display.display_device = params["display_device"]
        if params.get("view_transform") is not None:
            view.look = "None"  # a look belongs to one view transform
            view.view_transform = params["view_transform"]
        if params.get("look") is not None:
            wanted = params["look"]
            names = _choices(view, "look")
            view.look = next((n for n in names if n == wanted or n.split(" - ")[-1].lower() == str(wanted).lower()), wanted)
    except TypeError:
        options = {"display_device": _choices(display, "display_device"), "view_transform": _choices(view, "view_transform"),
                   "look": _choices(view, "look")}
        display.display_device, view.view_transform, view.look = before[:3]
        wrong = {k: params[k] for k in options if params.get(k) is not None and params[k] not in options[k]}
        return {"error": f"Blender has no {wrong}. Nothing was changed. It accepts {({k: options[k] for k in wrong})}."}
    if params.get("exposure") is not None:
        view.exposure = params["exposure"]
    if params.get("gamma") is not None:
        view.gamma = params["gamma"]
    return {"display_device": display.display_device, "view_transform": view.view_transform, "look": view.look,
            "exposure": view.exposure, "gamma": view.gamma,
            "available_view_transforms": _choices(view, "view_transform"), "available_looks": _choices(view, "look")}


# ── The numbers a search may change ──────────────────────────────────────────

def _center(objects):
    corners = [o.matrix_world @ Vector(c) for o in objects for c in (o.bound_box if o.type != "LIGHT" else [(0, 0, 0)])]
    if not corners:
        return Vector()
    low, high = (Vector(f(c[i] for c in corners) for i in range(3)) for f in (min, max))
    return (low + high) / 2


SHAPES = {"MESH", "CURVE", "SURFACE", "FONT", "META", "POINTCLOUD", "VOLUME"}


def _bounds(obj):
    """World corners of an object with everything that hangs on it. A rig or an empty has no volume of its own."""
    parts = [o for o in [obj, *obj.children_recursive] if o.type in SHAPES and not o.hide_render]
    return [o.matrix_world @ Vector(c) for o in parts for c in o.bound_box] or [obj.matrix_world.translation.copy() for _ in range(8)]


def _roots(solid):
    """The things to move: each shape, or what the shape hangs on, such as its rig."""
    out = []
    for obj in solid:
        while obj.parent is not None:
            obj = obj.parent
        if obj not in out:
            out.append(obj)
    return out


def _solid(scene):
    """Visible things with volume. A floor or backdrop is not something to move around."""
    kinds = SHAPES
    out = []
    for obj in scene.objects:
        if obj.type in kinds and not obj.hide_render and not getattr(obj, "is_shadow_catcher", False) and max(obj.dimensions) > 0:
            size = sorted(obj.dimensions)
            if size[0] >= 1e-3 * size[2] or obj.type == "FONT":
                out.append(obj)
    if len(out) > 1:  # a room or sky dome around the camera is a backdrop too
        eye = scene.camera.matrix_world.translation if scene.camera else None
        inside = [o for o in out if eye is not None and all(
            -1e-6 <= (o.matrix_world.inverted_safe() @ eye)[i] - min(c[i] for c in o.bound_box)
            and (o.matrix_world.inverted_safe() @ eye)[i] <= max(c[i] for c in o.bound_box) for i in range(3))]
        out = [o for o in out if o not in inside] or out
    return out


def _supports(scene):
    """Heights that things can stand on: the ground, and the top of every visible object."""
    tops = [max((o.matrix_world @ Vector(c)).z for c in o.bound_box) for o in scene.objects if o.type == "MESH" and not o.hide_render]
    return [0.0, *tops]


class Block:
    """A few numbers that belong together. `u` is the change from the state it was made in, so all zeros is that state."""
    movable = False
    rgb = False  # three numbers that change only their own colour channel, so one render shows all three slopes

    def __init__(self, label, group, names, scales, low=None, high=None, trust=None):
        self.label, self.group, self.names, self.scales = label, group, list(names), list(scales)
        self.trust = list(trust) if trust else [math.inf] * len(self.names)  # how far off the starting value is likely to be
        self.low = list(low) if low else [-math.inf] * len(self.names)
        self.high = list(high) if high else [math.inf] * len(self.names)

    def rebase(self):
        """Take the scene as it is now for the new zero."""

    def set(self, u):
        raise NotImplementedError

    def channels(self):
        """(owner, data path, how many numbers) for each animatable property this block writes."""
        return []

    def state(self):
        return [(owner, path, _read(owner, path)) for owner, path, _ in self.channels()]


def _read(owner, path):
    value = owner.path_resolve(path)
    return list(value) if hasattr(value, "__len__") else value


def _write(owner, path, value):
    head, _, attribute = path.rpartition(".")
    if path.endswith("]"):
        head, _, key = path.rpartition("[")
        owner.path_resolve(head)[int(key[:-1]) if key[:-1].isdigit() else key[:-1].strip("'\"")] = value
        return
    setattr(owner.path_resolve(head) if head else owner, attribute, value)


class Pose(Block):
    """Where one object stands, which way it faces and how big it is. It turns and grows about the middle of its foot,
    so a bottle on a table stays on the table."""
    movable = True
    NAMES = ("x", "y", "turn", "size", "z", "lean_x", "lean_y", "width", "height")
    MAIN = NAMES[:4]

    def __init__(self, obj, reach, supports, group="objects", sizes=True, twin=False):
        self.name, self.sizes = obj.name, sizes and not twin
        self.common, self.last = {}, None  # what a Shared block adds, and what was set last
        corners = _bounds(obj)
        self.size = max(max(max(c[i] for c in corners) - min(c[i] for c in corners) for i in range(3)), 1e-3)
        self.foot = min(c.z for c in corners)
        resting = any(abs(self.foot - level) < 0.12 * self.size for level in supports)
        step, near = reach * 0.02, self.size
        rows = {"x": (step, 0.35 * near, 1e9), "y": (step, 0.35 * near, 1e9), "turn": (0.06, 0.6, 1e9), "size": (0.03, 0.25, 1.6),
                "z": (step, (0.05 if resting or twin else 0.5) * near, 1e9), "lean_x": (0.05, 0.05 if resting else 0.3, 1e9),
                "lean_y": (0.05, 0.05 if resting else 0.3, 1e9), "width": (0.03, 0.12, 1.2), "height": (0.03, 0.15, 1.2)}
        names = self.NAMES if self.sizes else [n for n in self.NAMES if n not in {"size", "width", "height"}]
        self.rows = rows
        super().__init__(obj.name, group, names, [rows[n][0] for n in names], [-rows[n][2] for n in names], [rows[n][2] for n in names],
                         [rows[n][1] for n in names])
        self.rebase()

    @property
    def object(self):
        return bpy.data.objects[self.name]

    def rebase(self):
        obj = self.object
        world = obj.matrix_world
        corners = _bounds(obj)
        middle = sum(corners, Vector()) / len(corners)
        self.pin = Vector((middle.x, middle.y, min(c.z for c in corners)))
        self.local = world.inverted_safe() @ self.pin
        self.rotation, self.scale = obj.matrix_basis.to_quaternion(), obj.scale.copy()
        self.parent = Matrix() if obj.parent is None else obj.parent.matrix_world @ obj.matrix_parent_inverse
        self.unparent, self.up = self.parent.inverted_safe(), self.parent.to_quaternion().inverted()
        self.across = self._tallest_axis()

    def _tallest_axis(self):
        """Which of the object's own axes points up, so that 'height' means height however it was modelled."""
        up = self.rotation.inverted() @ (self.up @ Vector((0, 0, 1)))
        return max(range(3), key=lambda i: abs(up[i]))

    def set(self, u):
        obj, v = self.object, dict.fromkeys(self.NAMES, 0.0)
        self.last = list(u)
        v.update(zip(self.names, u))
        for name, value in self.common.items():
            v[name] += value
        turn = Euler((v["lean_x"], v["lean_y"], v["turn"])).to_quaternion()
        rotation = (self.up @ turn @ self.up.inverted()) @ self.rotation
        if self.sizes or self.common:
            grow = [v["size"]] * 3
            grow[self.across] += v["height"]
            flat = [i for i in range(3) if i != self.across]
            grow[flat[0]] += v["width"]
            grow[flat[1]] -= v["width"]
            obj.scale = [s * math.exp(g) for s, g in zip(self.scale, grow)]
        _set_rotation(obj, rotation)
        linear = rotation.to_matrix() @ Matrix.Diagonal(obj.scale)
        obj.location = self.unparent @ (self.pin + Vector((v["x"], v["y"], v["z"]))) - linear @ self.local

    def channels(self):
        obj = self.object
        return ([(obj, "location", 3), (obj, _rotation_path(obj), len(_read(obj, _rotation_path(obj))))]
                + ([(obj, "scale", 3)] if self.sizes or self.common else []))


class Shared(Block):
    """Numbers that several objects have in common. Six marbles of one size are one size to find, not six."""

    def __init__(self, label, poses, names, alone=False):
        self.poses, self.alone = poses, alone  # alone: the pose has no block of its own
        rows = poses[0].rows
        super().__init__(label, "objects", names, [rows[n][0] for n in names], [-rows[n][2] for n in names], [rows[n][2] for n in names],
                         [0.5 * poses[0].size if n == "z" else rows[n][1] for n in names])
        for pose in poses:
            pose.common = dict.fromkeys(names, 0.0)

    def set(self, u):
        for pose in self.poses:
            pose.common = dict(zip(self.names, u))
            pose.set(pose.last or [0.0] * len(pose.names))

    def channels(self):
        return [row for pose in self.poses for row in pose.channels()] if self.alone else []


def _alike(objects):
    """Groups of objects built from the same shape at the same size and height, such as chess pieces, wheels or chairs."""
    groups = {}
    for obj in objects:
        if obj.type != "MESH" or obj.children:
            continue
        size = max(max(obj.dimensions), 1e-6)
        key = (len(obj.data.vertices), len(obj.data.polygons), *(round(math.log(max(d, 1e-6)) * 50) for d in sorted(obj.dimensions)), round(min(c.z for c in _bounds(obj)) / size * 20))
        groups.setdefault(key, []).append(obj)
    return [g for g in groups.values() if len(g) > 1]


def _anchor(scene, roots, solid):
    """With no floor or backdrop in view, moving everything one way equals moving the camera the other way. Hold the biggest
    thing still, so that only one of the two is searched."""
    shown = [o for o in scene.objects if o.type in SHAPES and not o.hide_render and max(o.dimensions) > 0]
    if len(roots) < 2 or any(o not in solid for o in shown):
        return None
    def volume(obj):
        corners = _bounds(obj)
        return math.prod(max(max(c[i] for c in corners) - min(c[i] for c in corners), 1e-6) for i in range(3))
    ranked = sorted(roots, key=volume, reverse=True)
    return ranked[0] if volume(ranked[0]) > 3 * volume(ranked[1]) else None


def _rotation_path(obj):
    return {"QUATERNION": "rotation_quaternion", "AXIS_ANGLE": "rotation_axis_angle"}.get(obj.rotation_mode, "rotation_euler")


def _set_rotation(obj, quaternion):
    """Write a rotation in the object's own mode, on the branch nearest its last value, so keys never spin the long way round."""
    if obj.rotation_mode == "QUATERNION":
        obj.rotation_quaternion = quaternion if quaternion.dot(obj.rotation_quaternion) >= 0 else -quaternion
    elif obj.rotation_mode == "AXIS_ANGLE":
        axis, angle = quaternion.to_axis_angle()
        obj.rotation_axis_angle = (angle, *axis)
    else:
        obj.rotation_euler = quaternion.to_euler(obj.rotation_mode, obj.rotation_euler)


class CameraPose(Block):
    """A camera that circles, turns, nears and zooms around what it looks at. These barely undo one another, unlike x, y and z."""
    movable = True

    def __init__(self, obj, pivot, zoom=True, group="camera"):
        self.name, self.pivot_guess, self.zoom = obj.name, pivot, zoom
        fov = obj.data.angle if obj.data.type == "PERSP" else 0.7
        names = ["around", "over", "roll", "pan", "tilt", "distance"] + (["zoom"] if zoom else [])
        super().__init__(obj.name, group, names, [0.03, 0.03, 0.02, fov * 0.02, fov * 0.02, 0.03] + ([0.03] if zoom else []),
                         [-math.pi, -1.5, -math.pi, -1.5, -1.5, -2.5] + ([-1.8] if zoom else []),
                         [math.pi, 1.5, math.pi, 1.5, 1.5, 2.5] + ([1.8] if zoom else []),
                         [0.4, 0.3, 0.03, 0.3 * fov, 0.3 * fov, 0.35] + ([0.3] if zoom else []))
        self.rebase()

    @property
    def object(self):
        return bpy.data.objects[self.name]

    def rebase(self):
        obj = self.object
        matrix = obj.matrix_world
        self.rotation = matrix.to_quaternion()
        ahead = self.rotation @ Vector((0, 0, -1))
        self.distance = max((self.pivot_guess - matrix.translation).dot(ahead), 0.05 * (self.pivot_guess - matrix.translation).length, 0.01)
        self.pivot = matrix.translation + ahead * self.distance
        self.lens = obj.data.ortho_scale if obj.data.type == "ORTHO" else obj.data.lens
        self.scale = matrix.to_scale()

    def set(self, u):
        obj = self.object
        orbit = Euler((0, 0, u[0])).to_quaternion() @ self.rotation @ Euler((u[1], 0, 0)).to_quaternion()
        place = self.pivot + orbit @ Vector((0, 0, self.distance * math.exp(u[5])))
        look = orbit @ Euler((u[4], u[3], u[2])).to_quaternion()
        world = Matrix.LocRotScale(place, look, self.scale)
        if obj.parent is not None:
            world = (obj.parent.matrix_world @ obj.matrix_parent_inverse).inverted_safe() @ world
        obj.location = world.to_translation()
        _set_rotation(obj, world.to_quaternion())
        if self.zoom:
            if obj.data.type == "ORTHO":
                obj.data.ortho_scale = self.lens * math.exp(-u[6])
            else:
                obj.data.lens = max(self.lens * math.exp(u[6]), 1.0)

    def channels(self):
        obj = self.object
        out = [(obj, "location", 3), (obj, _rotation_path(obj), len(_read(obj, _rotation_path(obj))))]
        return out + ([(obj.data, "ortho_scale" if obj.data.type == "ORTHO" else "lens", 1)] if self.zoom else [])


class LightPose(Block):
    movable = True

    def __init__(self, obj, center):
        self.name, self.center, self.kind = obj.name, center, obj.data.type
        reach = max((obj.matrix_world.translation - center).length, 0.1)
        moves = self.kind != "SUN"
        turns = self.kind in {"SUN", "SPOT", "AREA"}
        softness = {"SUN": "angle", "AREA": "size"}.get(self.kind, "shadow_soft_size")
        self.moves, self.turns = moves, turns
        self.soft = [softness] + (["size_y"] if self.kind == "AREA" and obj.data.shape in {"RECTANGLE", "ELLIPSE"} else [])
        self.cone = self.kind == "SPOT"
        names = (["x", "y", "z"] if moves else []) + (["tilt_x", "tilt_y"] if turns else []) + ["softness"] + (["cone"] if self.cone else [])
        scales = ([reach * 0.05] * 3 if moves else []) + ([0.06] * 2 if turns else []) + [0.2] + ([0.06] if self.cone else [])
        n = len(names) - 1 - self.cone
        super().__init__(obj.name, "lights", names, scales, [-math.inf] * n + [-3] + [-2] * self.cone, [math.inf] * n + [3] + [1] * self.cone,
                         ([0.6 * reach] * 3 if moves else []) + ([0.6] * 2 if turns else []) + [1.0] + ([0.3] if self.cone else []))
        self.rebase()

    @property
    def object(self):
        return bpy.data.objects[self.name]

    def rebase(self):
        obj = self.object
        self.base = (obj.location.copy(), obj.matrix_basis.to_quaternion())
        self.softness = [max(getattr(obj.data, name), 0.002) for name in self.soft]
        self.angle = obj.data.spot_size if self.cone else 0

    def set(self, u):
        obj, u = self.object, list(u)
        if self.moves:
            obj.location = self.base[0] + Vector(u[:3])
            u = u[3:]
        if self.turns:
            _set_rotation(obj, self.base[1] @ Euler((u[0], u[1], 0)).to_quaternion())
            u = u[2:]
        for name, value in zip(self.soft, self.softness):
            setattr(obj.data, name, min(value * math.exp(u[0]), math.pi if name == "angle" else 1e4))
        if self.cone:
            obj.data.spot_size = min(self.angle * math.exp(u[1]), math.pi)

    def shine_from(self, direction, distance):
        """Put the lamp on that side of the subject, pointing at it."""
        obj = self.object
        if self.moves:
            obj.location = self.center + direction * distance
        if self.turns:
            _set_rotation(obj, (-direction).to_track_quat("-Z", "Y"))
        bpy.context.view_layer.update()
        self.rebase()

    def channels(self):
        obj = self.object
        out = [(obj, "location", 3)] if self.moves else []
        if self.turns:
            out.append((obj, _rotation_path(obj), len(_read(obj, _rotation_path(obj)))))
        return out + [(obj.data, name, 1) for name in self.soft] + ([(obj.data, "spot_size", 1)] if self.cone else [])


class Power(Block):
    """Red, green and blue strength, in doublings. Strength times colour is what lights the scene, so fit the product."""
    rgb = True

    def __init__(self, label, group, read, write, channels):
        self.read, self.write, self.paths = read, write, channels
        self.tint = 0.8 if group == "world" else 0.35
        super().__init__(label, group, ["red_light", "green_light", "blue_light"], [0.15] * 3, [-12] * 3, [12] * 3, [2.0] * 3)
        self.rebase()

    def rebase(self):
        strength, color = self.read()
        top = max(strength * max(color), 0)
        self.floor = max(top * 1e-3, 1e-4)
        self.base = [math.log2(max(strength * c, self.floor)) for c in color]

    def set(self, u):
        light = [2 ** (b + v) for b, v in zip(self.base, u)]
        light = [0.0 if v <= self.floor * 1.01 else v for v in light]
        top = max(max(light), 1e-9)
        self.write(top, [v / top for v in light])

    def channels(self):
        return self.paths()


class Numbers(Block):
    """Plain numbers at a data path, optionally eased through `curve` (a power, for colours) and limited to a range."""

    def __init__(self, label, group, owner, path, names, scale, low, high, curve=1.0):
        self.owner, self.path, self.curve = owner, path, curve
        self.count = len(names)
        super().__init__(label, group, names, [scale] * self.count, [0] * self.count, [0] * self.count, [scale * 6] * self.count)
        self.rgb = names == ["red", "green", "blue"]
        self.limits = (low, high)
        self.rebase()

    def _now(self):
        value = _read(self.owner(), self.path)
        return value if isinstance(value, list) else [value]

    def rebase(self):
        self.whole = self._now()
        self.base = [max(v, 0) ** (1 / self.curve) if self.curve != 1 else v for v in self.whole[:self.count]]
        self.low = [self.limits[0] - b for b in self.base]
        self.high = [self.limits[1] - b for b in self.base]

    def set(self, u):
        value = [min(max(b + v, self.limits[0]), self.limits[1]) for b, v in zip(self.base, u)]
        if self.curve != 1:
            value = [max(v, 0) ** self.curve for v in value]
        value += self.whole[self.count:]
        _write(self.owner(), self.path, value if isinstance(_read(self.owner(), self.path), list) else value[0])

    def channels(self):
        return [(self.owner(), self.path, len(self.whole))]


def _driven(obj, *paths):
    data = obj.animation_data
    return bool(data and any(d.data_path in paths for d in data.drivers))


def _held(obj):
    return any(not c.mute and c.influence > 0 for c in obj.constraints)


def _light_power(obj):
    name = obj.name

    def write(strength, color):
        data = bpy.data.objects[name].data
        data.energy, data.color = strength, color
    return Power(name, "lights", lambda: (bpy.data.objects[name].data.energy, list(bpy.data.objects[name].data.color)), write,
                 lambda: [(bpy.data.objects[name].data, "energy", 1), (bpy.data.objects[name].data, "color", 3)])


def _world_blocks(scene):
    world = scene.world
    if world is None:
        return []
    name = world.name
    tree = world.node_tree if world.use_nodes else None
    shade = next((n for n in tree.nodes if n.type == "BACKGROUND"), None) if tree else None
    if shade is None:
        return [Numbers(name, "world", lambda: bpy.data.worlds[name], "color", ["red", "green", "blue"], 0.05, 0, 1, 2.2)] if tree is None else []
    path = f'node_tree.nodes["{bpy.utils.escape_identifier(shade.name)}"]'
    out = []

    def node():
        return bpy.data.worlds[name].node_tree.nodes[shade_name]
    shade_name = shade.name
    if shade.inputs["Color"].is_linked:
        out.append(Numbers(name, "world", lambda: bpy.data.worlds[name].node_tree, f'nodes["{bpy.utils.escape_identifier(shade_name)}"].inputs[1].default_value', ["strength"], 0.1, 0, 1000))
    else:
        def write(strength, color):
            node().inputs["Strength"].default_value = strength
            node().inputs["Color"].default_value = (*color, 1)
        tree_path = path[len("node_tree."):]
        out.append(Power(name, "world", lambda: (node().inputs["Strength"].default_value, list(node().inputs["Color"].default_value)[:3]), write,
                         lambda: [(bpy.data.worlds[name].node_tree, f"{tree_path}.inputs[1].default_value", 1),
                                  (bpy.data.worlds[name].node_tree, f"{tree_path}.inputs[0].default_value", 4)]))
    for other in tree.nodes:
        inside = f'nodes["{bpy.utils.escape_identifier(other.name)}"]'
        if other.type == "MAPPING" and any(link.to_node.type == "TEX_ENVIRONMENT" for o in other.outputs for link in o.links):
            out.append(Numbers(f"{name} turn", "world", lambda: bpy.data.worlds[name].node_tree, f"{inside}.inputs[2].default_value[2]", ["turn"], 0.1, -100, 100))
        if other.type == "TEX_SKY" and hasattr(other, "sun_elevation"):
            out.append(Numbers(f"{name} sun height", "world", lambda: bpy.data.worlds[name].node_tree, f"{inside}.sun_elevation", ["height"], 0.05, 0, math.pi / 2))
            out.append(Numbers(f"{name} sun turn", "world", lambda: bpy.data.worlds[name].node_tree, f"{inside}.sun_rotation", ["turn"], 0.1, -100, 100))
    return out


_COLOR_INPUTS = {"Base Color", "Color", "Color1", "Color2", "A", "B", "Emission Color"}
_VALUE_INPUTS = {"Roughness": (0.02, 1), "Metallic": (0, 1)}


def _material_blocks(material):
    """Every colour, roughness and metalness that nothing else drives, procedural colours included."""
    name, tree, out = material.name, material.node_tree, []
    if tree is None:
        return [Numbers(name, "materials", lambda: bpy.data.materials[name], "diffuse_color", ["red", "green", "blue"], 0.04, 0, 1, 2.2)]
    reached, queue = set(), [n for n in tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output]
    while queue:
        node = queue.pop()
        if node.name not in reached:
            reached.add(node.name)
            queue += [link.from_node for i in node.inputs for link in i.links]

    def owner():
        return bpy.data.materials[name].node_tree
    for node in tree.nodes:
        if node.name not in reached:
            continue
        path = f'nodes["{bpy.utils.escape_identifier(node.name)}"]'
        label = f"{name}" if node.type == "BSDF_PRINCIPLED" else f"{name}/{node.name}"
        if node.type == "RGB":
            out.append(Numbers(label, "materials", owner, f"{path}.outputs[0].default_value", ["red", "green", "blue"], 0.04, 0, 1, 2.2))
        if node.type == "VALTORGB":
            for i in range(len(node.color_ramp.elements)):
                out.append(Numbers(f"{label} stop {i + 1}", "materials", owner, f"{path}.color_ramp.elements[{i}].color", ["red", "green", "blue"], 0.04, 0, 1, 2.2))
        if not (node.type.startswith("BSDF") or node.type in {"EMISSION", "MIX", "MIX_RGB", "SUBSURFACE_SCATTERING"}):
            continue
        glowing = node.type == "EMISSION" or ("Emission Strength" in node.inputs and node.inputs["Emission Strength"].default_value > 0)
        for i, socket in enumerate(node.inputs):
            if socket.is_linked or not socket.enabled or getattr(socket, "is_inactive", False):
                continue
            where = f"{path}.inputs[{i}].default_value"
            if socket.type == "RGBA" and socket.name in _COLOR_INPUTS and (socket.name != "Emission Color" or glowing):
                out.append(Numbers(f"{label} {socket.name.lower()}" if socket.name not in {"Base Color", "Color"} else label, "materials", owner, where,
                                   ["red", "green", "blue"], 0.04, 0, 1, 2.2))
            elif socket.type == "VALUE" and socket.name in _VALUE_INPUTS:
                low, high = _VALUE_INPUTS[socket.name]
                out.append(Numbers(label, "materials", owner, where, [socket.name.lower()], 0.08, low, high))
            elif socket.type == "VALUE" and glowing and socket.name in {"Strength", "Emission Strength"}:
                out.append(Numbers(label, "materials", owner, where, ["glow"], max(0.1 * socket.default_value, 0.05), 0, 1e4))
    return out


def _custom_block(text):
    """Any animatable number, such as objects["Rig"].pose.bones["Arm"].rotation_euler or a modifier setting."""
    if not text.startswith(("objects[", "materials[", "lights[", "cameras[", "worlds[", "shape_keys[", "node_groups[", "meshes[", "curves[", "armatures[", "scenes[")):
        raise ValueError(f"'{text}' does not name a data block. Start the path with one, such as objects[\"Cube\"].modifiers[\"Bevel\"].width.")
    quote = text[text.index("[") + 1]
    end = text.index(quote + "]", text.index("[") + 2) + 2
    block, path = text[:end], text[end:].lstrip(".")
    if quote not in "'\"" or not path:
        raise ValueError(f"'{text}' stops at a data block. Add the property to fit, such as .location.")
    try:
        owner = bpy.data.path_resolve(block)
        value = _read(owner, path)
        head, _, attribute = path.rpartition(".")
        holder = owner.path_resolve(head) if head else owner
        prop = holder.bl_rna.properties.get(attribute.split("[")[0])
    except (ValueError, KeyError, AttributeError) as exc:
        raise ValueError(f"Blender has nothing at '{text}': {exc}. Look the name up with scene.object_info or runtime.rna_describe.") from exc
    values = value if isinstance(value, list) else [value]
    if any(isinstance(v, (bool, str)) or not isinstance(v, (int, float)) for v in values):
        raise ValueError(f"'{text}' is not a number, so it cannot be fitted.")
    low, high = (prop.hard_min, prop.hard_max) if prop is not None and hasattr(prop, "hard_min") else (-1e6, 1e6)
    angle = prop is not None and getattr(prop, "subtype", "") in {"EULER", "ANGLE"}
    scale = 0.05 if angle else max(0.05 * max(abs(v) for v in values), 0.02)
    return Numbers(text, "custom", lambda: bpy.data.path_resolve(block), path, [str(i) for i in range(len(values))] if len(values) > 1 else ["value"],
                   scale, max(low, -1e6), min(high, 1e6))


def _still_blocks(scene, groups, keep, paths):
    solid = _solid(scene)
    center = _center(solid)
    camera = scene.camera
    supports = _supports(scene)
    skipped, blocks = [], []
    if "camera" in groups and camera.name not in keep:
        if _held(camera) or _driven(camera, "location", "rotation_euler"):
            skipped.append(f"camera '{camera.name}': a constraint or driver holds it")
        else:
            blocks.append(CameraPose(camera, center))
    for obj in scene.objects:
        if "lights" in groups and obj.type == "LIGHT" and not obj.hide_render and obj.name not in keep:
            blocks.append(_light_power(obj))
            if _held(obj) or obj.parent is not None:
                skipped.append(f"position of light '{obj.name}': it has a parent or constraint")
            else:
                blocks.append(LightPose(obj, center))
    if "world" in groups:
        blocks += _world_blocks(scene)
    if "objects" in groups:
        distance = (center - camera.matrix_world.translation).length
        roots = [o for o in _roots(solid) if o.type not in {"CAMERA", "LIGHT"}]
        twins = {o.name: i for i, g in enumerate(_alike([o for o in roots if o.name not in keep])) for o in g}
        anchor = _anchor(scene, roots, solid) if any(isinstance(b, CameraPose) for b in blocks) else None
        shared = {}
        for obj in roots:
            if obj.name in keep:
                continue
            if _held(obj) or obj.rigid_body is not None and obj.rigid_body.type == "ACTIVE":
                skipped.append(f"object '{obj.name}': a constraint or physics moves it")
                continue
            pose = Pose(obj, distance, supports, twin=obj.name in twins or obj == anchor)
            if obj == anchor:
                blocks.append(Shared(obj.name, [pose], ["width", "height"], alone=True))
                continue
            blocks.append(pose)
            if obj.name in twins:
                shared.setdefault(twins[obj.name], []).append(pose)
        blocks += [Shared(f"{poses[0].name} and {len(poses) - 1} alike", poses, ["size", "z", "width", "height"]) for poses in shared.values() if len(poses) > 1]
    if "materials" in groups:
        seen = []
        for obj in scene.objects:
            if obj.hide_render or not hasattr(obj, "material_slots"):
                continue
            seen += [slot.material for slot in obj.material_slots if slot.material and slot.material not in seen]
        for material in seen:
            if material.name not in keep:
                blocks += _material_blocks(material)
    blocks += [_custom_block(text) for text in paths]
    return blocks, skipped


# ── Pictures as numbers ──────────────────────────────────────────────────────

def _load_picture(path):
    """Pixel values as saved (display values, 0 to 1), top row last as Blender keeps them."""
    import numpy as np
    image = bpy.data.images.load(path, check_existing=False)
    try:
        image.colorspace_settings.name = "Non-Color"
        width, height = image.size
        if not width or not height:
            raise ValueError(f"Blender cannot read the picture '{path}'.")
        flat = np.empty(width * height * image.channels, np.float32)
        image.pixels.foreach_get(flat)
        pixels = flat.reshape(height, width, image.channels)
        return pixels[..., :3].copy() if image.channels >= 3 else np.repeat(pixels[..., :1], 3, axis=2)
    finally:
        bpy.data.images.remove(image)


def _shrink(pixels, width, height):
    """Average the pixels that fall in each new pixel."""
    import numpy as np

    def along(source, target):
        edges = np.linspace(0, source, target + 1)
        lower, upper = edges[:-1, None], edges[1:, None]
        cells = np.arange(source)[None]
        weight = np.clip(np.minimum(upper, cells + 1) - np.maximum(lower, cells), 0, None)
        return (weight / weight.sum(1, keepdims=True)).astype(np.float32)
    rows, columns = along(pixels.shape[0], height), along(pixels.shape[1], width)
    return np.einsum("ij,jkc->ikc", rows, np.einsum("kl,jlc->jkc", columns, pixels))


GRID = (32, 20)


class Level:
    """One size to compare at, with the blurs that let far-apart shapes still pull on each other."""
    _made = {}

    # Outlines tell where things are, whatever their colour; flat areas tell what colour they are. A sky that shades
    # differently must not pull the camera, so placing looks mostly at outlines and painting only at colours.
    LOOKS = {"all": (1.0, 1.5), "places": (0.3, 2.0), "colours": (1.0, 0.0), "judge": (0.7, 2.0)}

    def __init__(self, width, height, blurs, samples, ignore=(), look="all"):
        import numpy as np
        color, detail = self.LOOKS[look]
        self.mask = [np.ones((height, width, 1), np.float32) for _ in blurs]  # 0 where the reference shows a caption or logo
        for mask, blur in zip(self.mask, blurs):
            for left, top, right, bottom in ignore:  # fractions from the top left; pictures here start at the bottom row
                near = blur + 0.5
                mask[max(math.floor((1 - bottom) * height - near), 0):max(math.ceil((1 - top) * height + near), 0), max(math.floor(left * width - near), 0):max(math.ceil(right * width + near), 0)] = 0
        self.detail = detail > 0
        mask = np.concatenate([np.repeat(m, 3, axis=2).ravel() for m in self.mask])
        self.parts = len(blurs) * (2 if self.detail else 1)  # outlines first, then colours
        self.weight = 1 / math.sqrt(width * height * 3 * self.parts)
        self.gain = np.concatenate(([mask * detail] if self.detail else []) + [mask * color]).astype(np.float32) * self.weight
        self.flat = np.concatenate(([mask * 0] if self.detail else []) + [mask * color]).astype(np.float32) * self.weight  # what an even grey adds
        self.size, self.blurs, self.samples = (width, height), blurs, samples

        def kernel(n, sigma):
            distance = np.arange(n)[None] - np.arange(n)[:, None]
            weight = np.exp(-0.5 * (distance / sigma) ** 2)
            return (weight / weight.sum(1, keepdims=True)).astype(np.float32)
        self.kernels = [(kernel(height, s), kernel(width, s)) if s else None for s in blurs]
        self.around = [(kernel(height, 2.5 * s + 1), kernel(width, 2.5 * s + 1)) for s in blurs] if self.detail else []
        self.rows, self.columns = np.arange(height) * GRID[1] // height, np.arange(width) * GRID[0] // width

    def footprint(self, change):
        """Which cells of a coarse grid a change shows in, with one cell of margin."""
        import numpy as np
        width, height = self.size
        size = np.abs(change[:width * height * 3]).reshape(height, width, 3).sum(2)
        cells = np.zeros((GRID[1], GRID[0]))
        np.maximum.at(cells, (self.rows[:, None], self.columns[None]), size)
        if cells.max() < 0.004 * self.weight:  # only noise, as when a ball turns on the spot
            return np.zeros((GRID[1], GRID[0]), bool)
        marked = np.pad(cells > 0.06 * max(cells.max(), 1e-9), 1)
        return (marked[1:-1, 1:-1] | marked[:-2, 1:-1] | marked[2:, 1:-1] | marked[1:-1, :-2] | marked[1:-1, 2:])

    def spread(self, print_):
        import numpy as np
        mask = print_[self.rows][:, self.columns].astype(np.float32)
        return np.tile(np.repeat(mask.ravel(), 3), self.parts)

    def features(self, picture):
        import numpy as np
        def blurred(by):
            return picture if by is None else np.einsum("ij,jkc->ikc", by[0], np.einsum("kl,jlc->jkc", by[1], picture))
        soft = [blurred(k) for k in self.kernels]
        out = [near - blurred(k) for near, k in zip(soft, self.around)] + soft
        return np.concatenate([o.ravel() for o in out]) * self.gain


class Settings:
    """Quick-look render settings for the length of one slice, then everything back as it was."""
    RENDER = ("filepath", "resolution_x", "resolution_y", "resolution_percentage", "use_persistent_data", "use_compositing", "use_sequencer",
              "use_border", "use_file_extension", "use_stamp")
    IMAGE = ("media_type", "file_format", "color_mode", "color_depth", "compression", "color_management")
    CYCLES = ("samples", "use_adaptive_sampling", "use_denoising", "device", "use_animated_seed", "time_limit")

    def __init__(self, scene):
        self.scene = scene

    def __enter__(self):
        scene, render = self.scene, self.scene.render
        self.saved = [(render, n, getattr(render, n)) for n in self.RENDER if hasattr(render, n)]
        self.saved += [(render.image_settings, n, getattr(render.image_settings, n)) for n in self.IMAGE if hasattr(render.image_settings, n)]
        self.saved += [(scene.cycles, n, getattr(scene.cycles, n)) for n in self.CYCLES if hasattr(scene.cycles, n)] if hasattr(scene, "cycles") else []
        self.saved += [(scene.eevee, "taa_render_samples", scene.eevee.taa_render_samples)] if hasattr(scene.eevee, "taa_render_samples") else []
        image = render.image_settings
        if hasattr(image, "media_type"):
            image.media_type = "IMAGE"
        image.file_format, image.color_mode, image.color_depth, image.compression = "PNG", "RGB", "16", 0
        image.color_management = "FOLLOW_SCENE"
        render.resolution_percentage, render.use_border, render.use_sequencer, render.use_stamp = 100, False, False, False
        render.use_persistent_data = True
        if bpy.app.background:
            render.use_compositing = False  # effects need a GPU, which a machine without a window may not have
        scene.cycles.use_adaptive_sampling, scene.cycles.use_denoising = False, False
        scene.cycles.device, scene.cycles.use_animated_seed, scene.cycles.time_limit = "CPU", False, 0
        return self

    def __exit__(self, *_):
        for owner, name, value in sorted(self.saved, key=lambda row: ("media_type", "file_format").index(row[1]) if row[1] in ("media_type", "file_format") else 2):
            try:
                setattr(owner, name, value)
            except (TypeError, AttributeError):
                pass

    def shoot(self, width, height, samples, path=None):
        scene, render = self.scene, self.scene.render
        render.resolution_x, render.resolution_y = width, height
        scene.cycles.samples = samples
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = samples
        render.filepath = path or _SCRATCH
        bpy.ops.render.render(write_still=True)
        return None if path else _load_picture(_SCRATCH)


_SCRATCH = os.path.join(tempfile.gettempdir(), f"openclaw_fit_{os.getpid()}.png")


# ── The search ───────────────────────────────────────────────────────────────

# How much a likely error in the block-in costs, as a share of the misfit. A copy that gets close pays nothing. One that
# cannot, because the scene lacks a shadow or a sky, must not bend a good camera to make up for it.
HOLD = float(os.environ.get("HOLD", 0.05))


class Search:
    """Damped Gauss-Newton over blocks of numbers. Every method that renders is a generator that yields after each render."""

    def __init__(self, scene, blocks):
        import numpy as np
        self.np, self.scene, self.blocks = np, scene, blocks
        self.settings, self.renders, self.stage = Settings(scene), 0, "starting"
        self.at, self.owner = [], []
        for block in blocks:
            self.at.append(slice(len(self.owner), len(self.owner) + len(block.names)))
            self.owner += [block] * len(block.names)
        self.x = np.zeros(len(self.owner))
        self.scale = np.array([s for b in blocks for s in b.scales], float)
        self.trust = np.array([t for b in blocks for t in b.trust], float)
        self.names = [n for b in blocks for n in b.names]
        self.prior = np.diag(1 / self.trust ** 2)
        for block, at in zip(blocks, self.at):
            if isinstance(block, Power):  # lamps vary a lot in strength and little in tint: a green floor is green paint, not a green lamp
                even = np.full((3, 3), 1 / 3)
                self.prior[at, at] = even / 2.5 ** 2 + (np.eye(3) - even) / block.tint ** 2
            if isinstance(block, CameraPose) and block.zoom:  # nearer and wider looks nearly the same, so a guess is often far off along that line
                far, zoom = at.start + 5, at.start + 6
                self.prior[far, far] = self.prior[zoom, zoom] = 1 / 0.3 ** 2 + 0.25 / 0.9 ** 2
                self.prior[far, zoom] = self.prior[zoom, far] = -1 / 0.3 ** 2 + 0.25 / 0.9 ** 2
        self.shown = [None] * len(blocks)
        self.log, self.prints = [], {}

    # where the search stands, for pausing and for going back
    def snapshot(self):
        view = self.scene.view_settings
        return [dict(b.__dict__) for b in self.blocks], self.x.copy(), view.view_transform, view.look

    def restore(self, saved):
        blocks, x, transform, look = saved
        view = self.scene.view_settings
        if (view.view_transform, view.look) != (transform, look):
            view.look = "None"
            view.view_transform, view.look = transform, look
        for block, state in zip(self.blocks, blocks):
            block.__dict__.update(state)
        self.x = x.copy()
        self.prints.clear()
        self.forget()
        self.show(self.x)

    best = None  # (cost, snapshot) of the closest copy so far

    def remember(self):
        """Judge the scene as it stands and keep it if nothing was closer. If something clearly was, go on from there.
        A generator, like all that render."""
        self.show(self.x)
        cost = self.judge()
        yield
        if self.best is None or cost <= self.best[0]:
            self.best = (cost, self.snapshot())
        elif cost > 1.03 * self.best[0]:
            self.restore(self.best[1])

    # numbers to scene to picture
    def show(self, x):
        for i, (block, at) in enumerate(zip(self.blocks, self.at)):
            part = x[at]
            if self.shown[i] is None or not self.np.array_equal(part, self.shown[i]):
                block.set([float(v) for v in part])
                self.shown[i] = part.copy()

    def forget(self):
        self.shown = [None] * len(self.blocks)

    def rebase(self, block):
        """The scene holds a new state of this block: count from there."""
        i = self.blocks.index(block)
        self.x[self.at[i]] = 0
        self.shown[i] = None

    def look(self, x, level):
        self.show(x)
        self.renders += 1
        return level.features(self.settings.shoot(*level.size, level.samples))

    def pick(self, *groups, test=None):
        return [i for i, b in enumerate(self.owner) if (not groups or b.group in groups) and (test is None or test(b))]

    def bounds(self):
        return (self.np.array([v for b in self.blocks for v in b.low], float), self.np.array([v for b in self.blocks for v in b.high], float))

    fast = True  # measure red, green and blue together

    def batches(self, chosen):
        """Numbers whose effect falls in separate parts of the picture can share one render."""
        units, k = [], 0
        while k < len(chosen):
            i = chosen[k]
            three = self.owner[i].rgb and self.fast and list(chosen[k:k + 3]) == [i, i + 1, i + 2]
            units.append(tuple(range(k, k + 3)) if three else (k,))
            k += len(units[-1])
        batches = []
        for unit in units:
            mark = self.prints.get(chosen[unit[0]])
            home = None
            if mark is not None and mark.mean() < 0.4:
                home = next((b for b in batches if len(b) < 8 and all(m is not None and not (m & mark).any() for _, m in b)), None)
            if home is None:
                batches.append([(unit, mark)])
            else:
                home.append((unit, mark))
        return batches

    def _tune(self, i, change):
        """Aim every test step at a small change that the picture still shows."""
        seen = float(self.np.linalg.norm(change))
        wanted = self.scale[i] * min(max((0.012 / seen) if seen > 1e-9 else 2, 0.5), 2)
        self.scale[i] = min(wanted, self.trust[i])

    @staticmethod
    def cost(residual):
        """Squared error, but a part of the picture the scene cannot show stops pulling so hard."""
        import numpy as np
        size = math.sqrt(residual.size)
        r = np.abs(residual) * size
        return float(np.where(r <= SOFT, r * r, SOFT * (2 * r - SOFT)).mean())

    def drift(self, x):
        """How far the numbers left the block-in, counted against what a rough block-in gets wrong. It keeps shapes the
        picture says little about where they were, instead of letting them roll away to explain a shadow."""
        return float(x @ self.prior @ x)

    def descend(self, chosen, level, target, turns, tolerance=0.01, slopes=None, stiff=HOLD):
        """Improve self.x over the chosen numbers. Returns (cost, slopes)."""
        np = self.np
        chosen = np.array(chosen, int)
        residual = self.look(self.x, level) - target
        yield
        # The further off the picture is, the less it can be trusted against the block-in.
        hold = stiff * self.cost(residual)
        cost, damping = self.cost(residual) + hold * self.drift(self.x), 0.03
        if not len(chosen):
            return self.cost(residual), None
        slopes = slopes.copy() if slopes is not None else None
        age = 1 if slopes is not None else 0
        for _ in range(turns):
            low, high = self.bounds()
            low, high = low[chosen], high[chosen]
            if slopes is None:
                slopes, age = np.zeros((residual.size, len(chosen)), np.float32), 0
                for batch in self.batches(chosen):
                    trial, steps = self.x.copy(), {}
                    for unit, _ in batch:
                        for k in unit:
                            i = chosen[k]
                            steps[k] = self.scale[i] if self.x[i] + self.scale[i] <= high[k] else -self.scale[i]
                            if self.x[i] + steps[k] < low[k]:
                                steps[k] = (high[k] - low[k]) / 4 or 1e-6
                            trial[i] += steps[k]
                    change = self.look(trial, level) - target - residual
                    yield
                    for unit, print_ in batch:
                        part = change if len(batch) == 1 else change * level.spread(print_)
                        if len(batch) == 1:
                            self.prints[chosen[unit[0]]] = level.footprint(part)
                        for c, k in enumerate(unit):
                            if len(unit) == 3:
                                slopes[c::3, k] = part[c::3] / steps[k]
                                self._tune(chosen[k], part[c::3])
                            else:
                                slopes[:, k] = part / steps[k]
                                self._tune(chosen[k], part)
            weight = np.minimum(1, SOFT / np.maximum(np.abs(residual) * math.sqrt(residual.size), 1e-9)).astype(np.float32)
            scaled = slopes * self.scale[chosen].astype(np.float32)
            pull = hold * self.scale[chosen][:, None] * self.prior[np.ix_(chosen, chosen)] * self.scale[chosen]
            normal = ((scaled * weight[:, None]).T @ scaled).astype(float)
            gradient = (scaled.T @ (weight * residual)).astype(float) + hold * self.scale[chosen] * (self.prior[chosen] @ self.x)
            diagonal = np.diag(normal).copy()
            normal += pull
            better = False
            for _ in range(5):
                here = self.x[chosen]
                free = ~(((here <= low + 1e-9) & (gradient > 0)) | ((here >= high - 1e-9) & (gradient < 0)))
                if not free.any():
                    break
                matrix = normal[np.ix_(free, free)] + np.diag(damping * (diagonal[free] + 0.02 * diagonal.max() + 1e-12))
                move = np.zeros(len(chosen))
                move[free] = -np.linalg.solve(matrix, gradient[free])
                move *= min(1, 12 / max(np.abs(move).max(), 1e-9))
                trial = self.x.copy()
                trial[chosen] = np.clip(here + move * self.scale[chosen], low, high)
                step = trial[chosen] - here
                after = self.look(trial, level) - target
                yield
                new = self.cost(after) + hold * self.drift(trial)
                if new < cost:
                    better = True
                    break
                damping *= 5
            if not better:
                if age == 0:
                    break
                slopes = None  # the slopes were old: measure again before giving up
                continue
            gain = 1 - new / cost
            # Correct the slopes with what this step showed, instead of measuring them all again.
            size = float(step @ step)
            if size > 0:
                slopes += np.outer((after - residual) - slopes @ step.astype(np.float32), step / size).astype(np.float32)
            self.x, residual, cost, age = trial, after, new, age + 1
            damping = max(damping / 4, 1e-4)
            if gain < tolerance:
                if age <= 1:
                    break
                slopes = None
            elif age >= 4:
                slopes = None
        self.show(self.x)
        return self.cost(residual), slopes


SOFT = 0.15  # differences above this (of 0 to 1) count linearly


class StillFit(Search):
    def __init__(self, scene, blocks, reference, transforms, ignore=()):
        super().__init__(scene, blocks)
        self.ignore = ignore
        self.reference, self.transforms = reference, transforms
        self.levels, self.shape = {}, reference.shape[:2]
        self.aspect = reference.shape[1] / reference.shape[0]

    def level(self, side, blurs, samples, look="all"):
        key = (side, tuple(blurs), samples, look)
        if key not in self.levels:
            width = side if self.aspect >= 1 else max(round(side * self.aspect), 16)
            height = max(round(side / self.aspect), 16) if self.aspect >= 1 else side
            level = Level(width, height, blurs, samples, self.ignore, look)
            self.levels[key] = (level, level.features(_shrink(self.reference, width, height)))
        return self.levels[key]

    def judge(self):
        """The one number that decides between two states of the scene."""
        level, target = self.level(200, (1.0,), 16, "judge")
        return self.cost(self.look(self.x, level) - target)

    def tidy(self):
        """Put back every object whose move did not make the sharp picture better. Things moved together carry along some
        that were right already."""
        cost, away = self.judge(), []
        yield
        for block, at in zip(self.blocks, self.at):
            if block.group == "objects" and self.np.abs(self.x[at] / self.scale[at]).max() > 0.2:
                away.append((float(self.np.abs(self.x[at] / self.trust[at]).max()), at.start, at))
        for _, _, at in sorted(away, reverse=True):
            moved = self.x[at].copy()
            self.x[at] = 0
            back = self.judge()
            yield
            if back < cost * 1.001:
                cost = back
            else:
                self.x[at] = moved
        self.show(self.x)

    def either(self, *routes):
        """Blurred pictures pull a rough block-in into place and shake a good one out of it. Take each way from the same
        start and keep the one that looks sharper."""
        start, ends = self.snapshot(), []
        for route in ([], *routes):  # or stay
            self.restore(start)
            for step in route:
                yield from step()
            level, target = self.level(160, (1.0,), 16, "places")
            ends.append((self.cost(self.look(self.x, level) - target), len(ends), self.snapshot()))
            yield
        self.log.append((self.stage, [_db(row[0]) for row in ends]))
        self.restore(min(ends)[2])

    def run(self):
        everything = self.pick()
        tone = self.pick("lights", "world", "materials", test=lambda b: not b.movable)
        light = self.pick("lights", "world", test=lambda b: isinstance(b, (Power, Numbers)))
        paint = [i for i in tone if self.owner[i].rgb] or tone
        camera = self.pick("camera")
        main = [i for i in self.pick("objects") if self.names[i] in Pose.MAIN] + self.pick("custom")
        self.stage = "brightness"
        yield from self.descend(paint, *self.level(48, (3.0,), 8, "colours"), turns=5)
        self.stage = "first light directions"  # a missing shadow would pull the camera
        yield from self.aim_lights()
        self.stage = "camera"
        yield from self.either(
            [lambda: self.descend(camera, *self.level(64, (4.0, 2.0), 8, "places"), turns=8), lambda: self.descend(camera, *self.level(96, (1.5,), 8, "places"), turns=5)],
            [lambda: self.descend(camera, *self.level(96, (1.5,), 8, "places"), turns=6)])
        self.stage = "colours"
        yield from self.descend(tone, *self.level(48, (2.0,), 8, "colours"), turns=4)
        self.stage = "object places"
        yield from self.either(
            [self.nudge_objects, lambda: self.descend(camera + main + tone, *self.level(64, (4.0, 1.5), 8, "places"), turns=8),
             lambda: self.descend(camera + main, *self.level(112, (1.5,), 8, "places"), turns=4), self.tidy],
            [lambda: self.descend(camera + main, *self.level(112, (1.5,), 8, "places"), turns=6), self.tidy])
        yield from self.remember()
        self.stage = "perspective"
        yield from self.try_perspectives(camera, main)
        yield from self.remember()
        self.stage = "light directions"
        yield from self.aim_lights()
        if len(self.transforms) > 1:
            self.stage = "colour handling"
            yield from self.try_transforms(tone, paint, self.transforms, turns=3)
        self.stage = "everything, small"
        yield from self.descend(everything, *self.level(80, (3.0, 1.0), 8), turns=12)
        yield from self.tidy()
        yield from self.remember()
        yield from self.escape(camera + main + tone, everything)
        self.stage = "surfaces"
        yield from self.try_surfaces()
        if len(self.transforms) > 1:
            self.stage = "colour handling, again"
            yield from self.try_transforms(tone, paint, self.transforms, turns=6, looks=True)
        yield from self.remember()
        self.stage = "stray objects"
        yield from self.nudge_objects(80, (1.5,), (0.35, 0.9))
        self.stage = "everything"
        yield from self.descend(everything, *self.level(112, (2.0, 0.7), 12), turns=12, tolerance=0.004)
        yield from self.tidy()
        yield from self.remember()
        self.stage = "odd objects"
        yield from self.rework_objects()
        self.stage = "surfaces, again"
        yield from self.try_surfaces()
        self.stage = "fine detail"
        self.fast = self.scene.view_settings.view_transform in {"Standard", "Filmic"}
        yield from self.descend(everything, *self.level(160, (1.5, 0.6), 16), turns=12, tolerance=0.004)
        yield from self.tidy()
        yield from self.remember()
        self.stage = "edges and highlights"
        yield from self.try_surfaces(200, (0.7,))
        yield from self.descend(everything, *self.level(240, (1.0,), 16), turns=6, tolerance=0.004)
        yield from self.remember()
        self.stage = "done"

    def try_perspectives(self, camera, main):
        """From near with a wide lens or from afar with a long one: a slow valley to walk along, so start at several places."""
        block = next((b for b in self.blocks if isinstance(b, CameraPose) and b.zoom), None)
        if block is None:
            return
        at = self.at[self.blocks.index(block)].start
        if len(main) > 50:  # many things hold the view already, and moving them all each time takes long
            main = []

        def from_there(change):
            def go():
                self.x[at + 5:at + 7] += change
                yield from self.descend(camera + main, *self.level(80, (3.0, 1.0), 8, "places"), turns=7)
            return [go, lambda: self.descend(camera + main, *self.level(112, (1.5,), 8, "places"), turns=3)]
        yield from self.either(*[from_there(change) for change in (-0.4, -0.8, 0.5)])

    def try_surfaces(self, side=96, blurs=(1.0,)):
        """A highlight that is not there yet gives no slope to follow, so try shiny, dull and metal outright."""
        level, target = self.level(side, blurs, 16)
        best = self.cost(self.look(self.x, level) - target)
        yield
        rough = {b.label: i for i, (b, n) in enumerate(zip(self.owner, self.names)) if n == "roughness"}
        metal = {b.label: i for i, (b, n) in enumerate(zip(self.owner, self.names)) if n == "metallic"}
        for label, i in rough.items():
            start = self.x.copy()
            for value in (0.05, 0.15, 0.3, 0.5, 0.8):
                for amount in ((0, 1) if label in metal else (None,)):
                    trial = start.copy()
                    trial[i] = value - self.owner[i].base[0]
                    if amount is not None:
                        trial[metal[label]] = amount - self.owner[metal[label]].base[0]
                    cost = self.cost(self.look(trial, level) - target)
                    yield
                    if cost < best * 0.995:
                        best, self.x = cost, trial
        self.show(self.x)

    def rework_objects(self, most=4):
        """A box turned the wrong way settles into a lean or a stretch. Start the worst objects again from another turn."""
        level, target = self.level(96, (1.5, 0.6), 10)
        residual = self.look(self.x, level) - target
        yield
        best, left = self.cost(residual), []
        for block, at in zip(self.blocks, self.at):
            if isinstance(block, Pose):
                trial = self.x.copy()
                trial[at.start] += self.scale[at.start] * 2
                mark = level.spread(level.footprint(self.look(trial, level) - target - residual))
                yield
                left.append((float(((residual * mark) ** 2).sum()), at))
        self.show(self.x)
        for _, at in sorted(left, key=lambda row: -row[0])[:most]:
            numbers, start, tries = list(range(at.start, at.stop)), self.x.copy(), []
            for turn in (0, 0.5, -0.5, 1.0):
                self.x = start.copy()
                self.x[at.start + 2] += turn
                self.x[at.start + 4:at.stop] = 0
                cost, _ = yield from self.descend(numbers, level, target, turns=4)
                tries.append((cost, self.x.copy()))
            cost, x = min(tries, key=lambda row: row[0])
            self.x = x if cost < best * 0.99 else start
            best = min(cost, best)
            self.show(self.x)

    def outline(self, block):
        """The part of the picture an object covers, as fractions from the bottom left, or None when it is out of sight."""
        from bpy_extras.object_utils import world_to_camera_view
        spots = [world_to_camera_view(self.scene, self.scene.camera, c) for c in _bounds(block.object)]
        if min(s.z for s in spots) <= 0:
            return None
        left, right, bottom, top = min(s.x for s in spots), max(s.x for s in spots), min(s.y for s in spots), max(s.y for s in spots)
        return (left, bottom, right, top) if right > 0 and top > 0 and left < 1 and bottom < 1 else None

    def worst_placed(self, most):
        """The objects with the largest misfit where they stand. In a crowd, most things are fine and cost only time."""
        level, target = self.level(96, (1.5,), 8, "places")
        width, height = level.size
        misfit = ((self.look(self.x, level) - target) ** 2)[:width * height * 3].reshape(height, width, 3).sum(2)
        ranked = []
        for block, at in zip(self.blocks, self.at):
            if isinstance(block, Pose):
                box = self.outline(block)
                if box is None:
                    continue
                left, right = max(int(box[0] * width) - 1, 0), min(int(box[2] * width) + 2, width)
                bottom, top = max(int(box[1] * height) - 1, 0), min(int(box[3] * height) + 2, height)
                ranked.append((float(misfit[bottom:top, left:right].sum()), at.start, block, at))
        return [(block, at) for _, _, block, at in sorted(ranked, key=lambda row: (-row[0], row[1]))[:most]]

    def nudge_objects(self, side=64, blurs=(2.0,), reaches=(0.6, 1.3), most=8):
        """Blurred pictures pull a shape a short way. Try each one further off, on the ground and up."""
        level, target = self.level(side, blurs, 8, "places")
        best = self.cost(self.look(self.x, level) - target)
        yield
        for block, at in self.worst_placed(most):
            start = self.x.copy()
            for reach in reaches:
                for angle in range(8):
                    trial = start.copy()
                    trial[at.start] += math.cos(angle * math.pi / 4) * block.size * reach
                    trial[at.start + 1] += math.sin(angle * math.pi / 4) * block.size * reach
                    cost = self.cost(self.look(trial, level) - target)
                    yield
                    if cost < best * 0.98:
                        best, self.x = cost, trial
            start = self.x.copy()
            for turn in (-0.8, -0.4, 0.4, 0.8):  # a box looks alike from both sides of its corner
                trial = start.copy()
                trial[at.start + 2] += turn
                cost = self.cost(self.look(trial, level) - target)
                yield
                if cost < best * 0.98:
                    best, self.x = cost, trial
        self.prints.clear()
        self.show(self.x)

    def aim_lights(self):
        """Shadows and shading tell where a lamp is, whatever its strength, so compare with brightness taken out."""
        np = self.np
        level, target = self.level(64, (1.5,), 12, "colours")
        goal = target.reshape(-1, 3)

        def unlike(features):
            total = 0.0
            seen = features.reshape(-1, 3)
            for c in range(3):
                basis = np.stack([seen[:, c], level.flat[::3]], 1)
                answer = np.linalg.lstsq(basis, goal[:, c], rcond=None)
                total += float(((basis @ answer[0] - goal[:, c]) ** 2).sum())
            return total
        for block in [b for b in self.blocks if isinstance(b, LightPose)]:
            power = next((b for b in self.blocks if isinstance(b, Power) and b.label == block.label), None)
            if power is None:
                continue
            self.show(self.x)
            before = self.snapshot()
            distance = max((block.object.location - block.center).length, 0.5)

            def place(way):
                self.restore(before)
                if way is not None:
                    block.shine_from(way, distance)
                    self.rebase(block)
            tries = [(unlike(self.look(self.x, level)), None)]
            yield
            for height in (20, 45, 70):
                for turn in range(12):
                    up = math.radians(height)
                    way = Vector((math.cos(turn * math.pi / 6) * math.cos(up), math.sin(turn * math.pi / 6) * math.cos(up), math.sin(up)))
                    place(way)
                    tries.append((unlike(self.look(self.x, level)), way))
                    yield
            tries.sort(key=lambda row: row[0])
            numbers = [i for i, b in enumerate(self.owner) if b in (block, power) or b.group == "world"]
            best = None
            for _, way in tries[:3] + [t for t in tries[3:] if t[1] is None]:
                place(way)
                cost, _ = yield from self.descend(numbers, level, target, turns=4)
                if best is None or cost < best[0] * 0.98:
                    best = (cost, self.snapshot())
            self.restore(best[1])

    def try_transforms(self, tone, paint, transforms, turns, looks=False):
        """The view transform and look are names, not numbers: refit the tones under each and keep the closest."""
        view = self.scene.view_settings
        level, target = self.level(72, (1.0,), 12, "colours")
        now = (view.view_transform, view.look)
        start, tried = self.x.copy(), []

        def attempt(transform, look, x, more):
            view.look = "None"
            view.view_transform = transform
            view.look = look
            self.x = x.copy()
            if (transform, look) != now:
                yield from self.descend(paint, *self.level(48, (2.0,), 8, "colours"), turns=4)
            cost, _ = yield from self.descend(tone, level, target, turns=more)
            self.log.append((transform, look, _db(cost)))
            tried.append((cost * (0.97 if (transform, look) == now else 1), transform, look, self.x.copy()))
        for transform in [now[0]] + [t for t in transforms if t != now[0]]:
            yield from attempt(transform, now[1] if transform == now[0] else "None", start, turns)
        tried.sort(key=lambda row: row[0])
        self.transforms = [now[0]] + [row[1] for row in tried[:3] if row[1] != now[0]]
        if looks:
            _, transform, look, x = tried[0]
            view.look = "None"
            view.view_transform = transform
            for other in _choices(view, "look"):
                if transform in {"AgX", "Filmic"} and other != look and any(w in other for w in ("Medium High Contrast", "- High Contrast", "Medium Low Contrast", "Punchy")):
                    yield from attempt(transform, other, x, 4)
            tried.sort(key=lambda row: row[0])
        _, transform, look, self.x = tried[0]
        view.look = "None"
        view.view_transform = transform
        view.look = look
        self.forget()
        self.show(self.x)

    def escape(self, main, everything):
        """If the copy is still far off, look for a better starting point near each object."""
        cost = self.judge()
        yield
        for _ in range(2):
            if cost < 0.0016:  # about 28 dB
                return
            self.stage = "second look"
            keep = (cost, self.x.copy())
            yield from self.nudge_objects()
            yield from self.descend(main, *self.level(64, (4.0, 1.5), 8), turns=5)
            yield from self.descend(everything, *self.level(80, (3.0, 1.0), 8), turns=6)
            yield from self.tidy()
            cost = self.judge()
            yield
            if cost > keep[0] * 0.95:
                if cost > keep[0]:
                    self.x = keep[1]
                    self.show(self.x)
                return


class BoneTurn(Block):
    """Which way one bone of a rig points."""
    movable = True

    def __init__(self, rig, bone):
        self.rig, self.bone = rig.name, bone
        super().__init__(f"{rig.name}:{bone}", "objects", ["bend_x", "bend_y", "bend_z"], [0.05] * 3, trust=[0.6] * 3)
        self.rebase()

    @property
    def object(self):
        return bpy.data.objects[self.rig].pose.bones[self.bone]

    def rebase(self):
        self.base = self.object.matrix_basis.to_quaternion()

    def set(self, u):
        _set_rotation(self.object, self.base @ Euler(u).to_quaternion())

    def channels(self):
        path = _rotation_path(self.object)
        return [(bpy.data.objects[self.rig], f'pose.bones["{bpy.utils.escape_identifier(self.bone)}"].{path}', len(_read(self.object, path)))]


def _moving_blocks(scene, names):
    """Turn what the caller wants animated into blocks: 'camera', an object, a light, 'Rig:Bone', or a data path."""
    camera, solid, blocks = scene.camera, _solid(scene), []
    distance = (_center(solid) - camera.matrix_world.translation).length
    for name in names:
        obj = camera if name == "camera" else scene.objects.get(name)
        rig, _, bone = name.partition(":")
        if obj is None and bone and rig in scene.objects and scene.objects[rig].type == "ARMATURE":
            if bone not in scene.objects[rig].pose.bones:
                raise ValueError(f"'{rig}' has no bone '{bone}'. Its bones: {[b.name for b in scene.objects[rig].pose.bones][:40]}.")
            blocks.append(BoneTurn(scene.objects[rig], bone))
        elif obj is None and "[" in name:
            blocks.append(_custom_block(name))
        elif obj is None:
            raise ValueError(f"Nothing here is called '{name}'. Use 'camera', one of {[o.name for o in scene.objects][:40]}, 'Rig:Bone', or a data path "
                             "such as objects[\"Cube\"].scale.")
        elif _held(obj):
            raise ValueError(f"A constraint moves '{name}', so its own keys would not show. Remove or bake the constraint first.")
        elif obj.type == "CAMERA":
            blocks.append(CameraPose(obj, _center(solid)))
        elif obj.type == "LIGHT":
            blocks += [_light_power(obj), LightPose(obj, _center(solid))]
        else:
            block = Pose(obj, distance, [], sizes=False)
            far = max(4 * block.size, 0.4 * distance)  # in one frame; a thing that left the picture must not run off to infinity
            block.low, block.high = ([side * far if n in "xyz" else side * math.pi for n in block.names] for side in (-1, 1))
            block.trust = [max(t, 0.1 * distance) if n in "xyz" else 0.7 for n, t in zip(block.names, block.trust)]
            blocks.append(block)
    return blocks


class MotionFit(Search):
    """Follow the moving things from frame to frame, then turn where they were into keyframes."""

    def __init__(self, scene, blocks, pictures, numbers, ignore=()):
        super().__init__(scene, blocks)
        self.pictures, self.numbers = pictures, numbers
        first = _load_picture(pictures[0])
        self.shape, self.aspect = first.shape[:2], first.shape[1] / first.shape[0]

        def size(side):
            return (side, max(round(side / self.aspect), 16)) if self.aspect >= 1 else (max(round(side * self.aspect), 16), side)
        self.rough = Level(*size(64), (4.0, 1.5), 8, ignore)
        self.sharp = Level(*size(128), (1.5, 0.6), 12, ignore)
        self.targets = {}
        self.apart = self.np.array([(b.size / 2 if isinstance(b, Pose) and n in "xyz" else 0.4) for b in blocks for n in b.names])
        self.jumps = any(isinstance(b, (Pose, BoneTurn)) for b in blocks)
        self.states, self.costs = [None] * len(pictures), [None] * len(pictures)
        self.keys = 0

    def target(self, i):
        if i not in self.targets:
            picture = _load_picture(self.pictures[i])
            if abs(picture.shape[1] / picture.shape[0] - self.aspect) > 0.01:
                raise ValueError(f"Reference frame {i + 1} has another shape than the first one. Use frames of one animation.")
            self.targets[i] = tuple(level.features(_shrink(picture, *level.size)) for level in (self.rough, self.sharp))
        return self.targets[i]

    def raw(self):
        return [value for b in self.blocks for _, _, value in b.state()]

    def pose(self, values):
        """Put the scene in this state and measure from it."""
        places = [(owner, path) for b in self.blocks for owner, path, _ in b.state()]
        for (owner, path), value in zip(places, values):
            _write(owner, path, value)
        bpy.context.view_layer.update()
        for block in self.blocks:
            block.rebase()
        self.x[:] = 0
        self.forget()

    def between(self, one, two, amount):
        """The state `amount` of the way from one to two; more than 1 carries the motion on."""
        from mathutils import Quaternion
        out = []
        for path, a, b in zip([path for block in self.blocks for _, path, _ in block.state()], one, two):
            if path.endswith(("rotation_euler", "rotation_quaternion")) and len(a) in (3, 4):
                qa, qb = (Euler(v).to_quaternion() if len(v) == 3 else Quaternion(v) for v in (a, b))
                turn = qa.inverted() @ qb
                axis, angle = turn.to_axis_angle()
                angle = angle - 2 * math.pi if angle > math.pi else angle
                q = qa @ Quaternion(axis, angle * amount)
                out.append(list(q.to_euler("XYZ", Euler(b))) if len(b) == 3 else list(q if q.dot(qb) >= 0 else -q))
            elif isinstance(a, list):
                out.append([p + (q - p) * amount for p, q in zip(a, b)])
            else:
                out.append(a + (b - a) * amount)
        return out

    def facing(self, state, other):
        """The first state's places with the other's rotations. A pale cone can roll over without the picture minding much,
        and must get the chance to stand up again."""
        paths = [path for block in self.blocks for _, path, _ in block.state()]
        return [b if "rotation" in path and "bones" not in path else a for path, a, b in zip(paths, state, other)]

    def stirred(self, i):
        """Which blocks may have moved: the reference changed where they stand since they were last looked at. Most things
        in most frames rest, and what rests needs no search and must not jitter."""
        from bpy_extras.object_utils import world_to_camera_view
        np = self.np
        width, height = self.rough.size
        now, count, out = self.target(i)[0], width * height * 3, []
        for n, block in enumerate(self.blocks):
            if self.seen[n] is not None:
                change = np.abs(now[-count:] - self.seen[n][-count:]).reshape(height, width, 3).max(2) / self.rough.weight > 0.012  # the finest colours come last
                if isinstance(block, Pose):
                    spots = [world_to_camera_view(self.scene, self.scene.camera, c) for c in _bounds(block.object)]
                    if min(s.z for s in spots) > 0:
                        left, right = (int(f(s.x for s in spots) * width) for f in (min, max))
                        bottom, top = (int(f(s.y for s in spots) * height) for f in (min, max))  # pictures start at the bottom row
                        change = change[max(bottom, 0):max(top + 1, 0), max(left, 0):max(right + 1, 0)]
                if not change.any():
                    continue
            out.append(n)
        return out

    def only(self, blocks, state, rest):
        """`state` for these blocks and `rest` for all others."""
        owners = [n for n, block in enumerate(self.blocks) for _ in block.state()]
        return [a if n in blocks else b for n, a, b in zip(owners, state, rest)]

    def settle(self, i, guesses, slopes, moving=None):
        """Find frame i, starting from the best of some guesses."""
        rough, sharp = self.target(i)
        everything = [k for n in moving for k in range(self.at[n].start, self.at[n].stop)] if moving is not None else self.pick()
        ranked = []
        for guess in guesses:
            self.pose(guess)
            ranked.append((self.cost(self.look(self.x, self.rough) - rough), len(ranked)))
            yield
        self.pose(guesses[min(ranked)[1]])
        _, slopes[0] = yield from self.descend(everything, self.rough, rough, turns=5, slopes=slopes[0], stiff=0.01)
        cost, slopes[1] = yield from self.descend(everything, self.sharp, sharp, turns=5, slopes=slopes[1], stiff=0.005)
        return cost

    def search_wider(self, i, slopes, moving=None):
        """The thing jumped further than its blur reaches, or only its shadow is in the right place. Look around it, along
        the light (which keeps the shadow) and along the line of sight (which keeps the outline)."""
        rough, sharp = self.target(i)
        self.pose(self.raw())
        found = [(self.cost(self.look(self.x, self.rough) - rough), self.x.copy())]
        yield
        eye = self.scene.camera.matrix_world.translation.copy()
        lamps = [o for o in self.scene.objects if o.type == "LIGHT" and not o.hide_render]
        for n, (block, at) in enumerate(zip(self.blocks, self.at)):
            if moving is not None and n not in moving:
                continue
            if isinstance(block, BoneTurn):  # parents come first, and each starts from the best found so far
                start = min(found, key=lambda row: row[0])[1]
                for axis in range(3):
                    for angle in (-0.7, -0.3, 0.3, 0.7):
                        trial = start.copy()
                        trial[at.start + axis] += angle
                        found.append((self.cost(self.look(trial, self.rough) - rough), trial))
                        yield
            if not isinstance(block, Pose):
                continue
            here = block.pin.copy()
            rays = [(here - eye).normalized()] + [
                (o.matrix_world.to_quaternion() @ Vector((0, 0, -1)) if o.data.type == "SUN" else (here - o.matrix_world.translation).normalized()) for o in lamps[:3]]
            moves = [ray * (side * block.size * reach) for ray in rays for side in (-1, 1) for reach in (0.5, 1, 1.8, 3, 4.5)]
            for reach in (0.7, 1.5, 3.0):
                for turn in range(8):
                    along, up = math.cos(turn * math.pi / 4) * block.size * reach, math.sin(turn * math.pi / 4) * block.size * reach
                    moves += [Vector((along, up, 0)), Vector((along, 0, up))]
            start = min(found, key=lambda row: row[0])[1]
            for move in moves:
                trial = start.copy()
                for axis, value in zip("xyz", move):
                    trial[at.start + block.names.index(axis)] += value
                found.append((self.cost(self.look(trial, self.rough) - rough), trial))
                yield
        found.sort(key=lambda row: row[0])
        picks = [found[0]]
        for row in found[1:]:  # the runner-up only if it is another place, not the next step of the same one
            if len(picks) < 3 and all((self.np.abs(row[1] - other[1]) / self.apart).max() > 1 for other in picks):
                picks.append(row)
        states = []
        for _, x in picks:
            self.show(x)
            states.append(self.raw())
        best = None
        for state in states:
            slopes[:] = [None, None]
            cost = yield from self.settle(i, [state], slopes, moving)
            if best is None or cost < best[0]:
                best = (cost, self.raw(), list(slopes))
        self.pose(best[1])
        slopes[:] = best[2]
        return best[0]

    def run(self):
        slopes, before = [None, None], None
        now = self.raw()
        self.seen = [None] * len(self.blocks)
        count = len(self.pictures)
        for i, frame in enumerate(self.numbers):
            self.stage = f"frame {i + 1} of {count}"
            self.scene.frame_set(frame)
            last = self.states[i - 1] if i else now
            guesses = [last]
            if i > 1:
                ahead = self.between(self.states[i - 2], last, 2)
                guesses += [ahead, self.facing(ahead, self.states[0])]
            moving = self.stirred(i)
            if moving != before:
                slopes, before = [None, None], moving
            guesses = [self.only(moving, guess, last) for guess in guesses]
            cost = yield from self.settle(i, guesses, slopes, moving)
            typical = sorted(c for c in self.costs if c is not None)
            if self.jumps and typical and cost > max(2 * typical[len(typical) // 2], 2e-5):
                here = (cost, self.raw())
                slopes, before, moving = [None, None], None, list(range(len(self.blocks)))  # something else may have come into view
                wider = yield from self.search_wider(i, slopes, moving)
                if wider > here[0]:
                    self.pose(here[1])
                    cost = here[0]
                else:
                    cost = wider
            self.states[i], self.costs[i] = self.raw(), cost
            for n in moving:
                self.seen[n] = self.target(i)[0]
            self.targets.pop(i - 3, None)
        for _ in range(2):
            limit = max(2 * sorted(self.costs)[count // 2], 2e-5)
            good = [i for i in range(count) if self.costs[i] <= limit]
            odd = sorted((i for i in range(count) if self.costs[i] > limit), key=lambda i: min((abs(i - g) for g in good), default=0))
            for i in odd if good else []:
                self.stage = f"checking frame {i + 1} again"
                before, after = max((g for g in good if g < i), default=None), min((g for g in good if g > i), default=None)
                guesses = [self.states[g] for g in (before, after) if g is not None] + [self.states[i]]
                if len(guesses) == 3:
                    guesses.insert(0, self.between(self.states[before], self.states[after], (i - before) / (after - before)))
                guesses += [self.facing(guesses[0], self.states[0])]
                self.scene.frame_set(self.numbers[i])
                cost = yield from self.settle(i, guesses, [None, None])
                if cost > limit and self.jumps:
                    here = (cost, self.raw())
                    self.pose(guesses[0])
                    cost = yield from self.search_wider(i, [None, None])
                    if cost > here[0]:
                        cost = here[0]
                        self.pose(here[1])
                if cost < self.costs[i]:
                    self.states[i], self.costs[i] = self.raw(), cost
                if self.costs[i] <= limit:
                    good.append(i)
        self.stage = "done"

    def write_keys(self, every):
        """Key each property where a straight line between keys would miss it."""
        done = [i for i, state in enumerate(self.states) if state is not None]
        places = [(owner, path) for b in self.blocks for owner, path, _ in b.state()]
        reach = max((b.distance for b in self.blocks if isinstance(b, CameraPose)), default=0) or (
            _center(_solid(self.scene)) - self.scene.camera.matrix_world.translation).length
        self.keys = 0
        for k, (owner, path) in enumerate(places):
            rows = [self.states[i][k] if isinstance(self.states[i][k], list) else [self.states[i][k]] for i in done]
            span = max(abs(v) for row in rows for v in row) or 1
            allowed = 0.0015 * reach if path == "location" else 0.006 if "rotation" in path else 0.01 * span
            chosen = done if every else [done[j] for j in _corners([self.numbers[i] for i in done], rows, allowed)]
            for i in chosen:
                value = self.states[i][k]
                _write(owner, path, value)
                if path.endswith("]") and path[path.rindex("[") + 1:-1].isdigit():
                    owner.keyframe_insert(path[:path.rindex("[")], index=int(path[path.rindex("[") + 1:-1]), frame=self.numbers[i])
                else:
                    owner.keyframe_insert(path, frame=self.numbers[i])
            self.keys += len(chosen)
            for curve in _curves(owner):
                if path.startswith(curve.data_path):
                    for point in curve.keyframe_points:
                        point.interpolation = "LINEAR"
        self.scene.frame_set(self.numbers[0])
        return done


def _corners(times, rows, allowed):
    """Fewest points (Douglas and Peucker) whose straight lines stay within `allowed` of every row."""
    keep, spans = {0, len(rows) - 1}, [(0, len(rows) - 1)]
    while spans:
        a, b = spans.pop()
        worst, where = 0, None
        for i in range(a + 1, b):
            t = (times[i] - times[a]) / (times[b] - times[a])
            off = max(abs(p + (q - p) * t - v) for p, q, v in zip(rows[a], rows[b], rows[i]))
            if off > worst:
                worst, where = off, i
        if worst > allowed:
            keep.add(where)
            spans += [(a, where), (where, b)]
    return sorted(keep)


def _bags(action):
    """Whatever holds the curves: the action itself up to 4.x, channel bags from 5.0."""
    if hasattr(action, "fcurves"):
        return [action]
    return [bag for layer in action.layers for strip in layer.strips for bag in strip.channelbags]


def _curves(owner):
    data = owner.animation_data
    return [c for bag in _bags(data.action) for c in bag.fcurves] if data and data.action else []


def _take_over(scene, blocks):
    """Free the channels to be fitted from any old keys, on a copy, so undo has the original."""
    before = []
    for owner in {o.as_pointer(): o for b in blocks for o, _, _ in b.channels()}.values():
        paths = {path.rpartition("[")[0] if path.endswith("]") and path[-2].isdigit() else path for b in blocks for o, path, _ in b.channels() if o == owner}
        data = owner.animation_data
        old = data.action if data else None
        slot = getattr(data, "action_slot", None) if data else None
        before.append((owner, old, list(old.slots).index(slot) if old and slot is not None else None))
        if old is None:
            continue
        data.action = old.copy()
        if slot is not None:
            data.action_slot = data.action.slots[before[-1][2]]
        for bag in _bags(data.action):
            for curve in [c for c in bag.fcurves if c.data_path in paths]:
                bag.fcurves.remove(curve)
    return before


# ── The session that the bridge commands share ───────────────────────────────

_SESSION: dict = {}
SLICE = 3.0


def _check_scene():
    scene = bpy.context.scene
    if scene.camera is None:
        raise ValueError("The scene has no active camera, so there is nothing to compare. Add one that sees roughly what the reference shows.")
    if not _solid(scene):
        raise ValueError("The scene has no visible objects. Block in the main shapes first; fitting moves and colours what is there, it does not add shapes.")
    if scene.render.engine not in {"CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"}:
        raise ValueError(f"Render engine {scene.render.engine} does not show materials and lights. Set cycles or eevee with scene.render_settings.")
    return scene


def _reference(path):
    path = os.path.abspath(os.path.expanduser(str(path or "")))
    if not os.path.isfile(path):
        raise ValueError(f"Reference picture not found: '{path}'.")
    if not path.lower().endswith(SUFFIXES):
        raise ValueError(f"'{os.path.basename(path)}' is not a picture this can read. Use {', '.join(SUFFIXES)}.")
    return _load_picture(path)


def _match_shape(scene, reference):
    """The render must have the reference's shape, or no two pixels mean the same thing."""
    render = scene.render
    height, width = reference.shape[:2]
    old = (render.resolution_x, render.resolution_y)
    if abs(old[0] / old[1] - width / height) > 0.005:
        scale = max(old) / max(width, height)
        render.resolution_x, render.resolution_y = max(round(width * scale), 4), max(round(height * scale), 4)
        render.pixel_aspect_x = render.pixel_aspect_y = 1
    return old


def _values(blocks):
    out = {}
    for block in blocks:
        row = out.setdefault(block.group, {}).setdefault(block.label, {})
        for owner, path, value in block.state():
            name = path.rpartition(".")[2] if not path.endswith("default_value") else "+".join(block.names)
            row[name] = [round(v, 4) for v in value] if isinstance(value, list) else round(value, 4)
    return out


def handle_fit_start(params):
    scene = _check_scene()
    groups = params.get("what") or list(GROUPS)
    wrong = [g for g in groups if g not in GROUPS]
    if wrong:
        return {"error": f"Cannot fit {wrong}. Choose from {list(GROUPS)}. Nothing was changed."}
    names = [o.name for o in scene.objects] + [m.name for m in bpy.data.materials]
    missing = [n for n in params.get("keep") or [] if n not in names]
    if missing:
        return {"error": f"'keep' names nothing in this scene: {missing}. Nothing was changed."}
    reference = _reference(params.get("reference"))
    bpy.context.view_layer.update()
    blocks, skipped = _still_blocks(scene, groups, set(params.get("keep") or []), params.get("paths") or [])
    view = scene.view_settings
    transforms = [t for t in _choices(view, "view_transform") if t in {"Standard", "AgX", "Filmic", "Khronos PBR Neutral"}] if "color" in groups else []
    if not blocks and not transforms:
        return {"error": f"Nothing to fit is left: {skipped}. Nothing was changed."}
    before = _before(scene, blocks)
    _match_shape(scene, reference)
    search = StillFit(scene, blocks, reference, transforms, params.get("ignore") or ())
    with search.settings:
        search.best = (search.judge(), search.snapshot())
    _SESSION.clear()
    _SESSION.update(kind="still", search=search, work=search.run(), before=before, skipped=skipped, scene=scene.name, paused=None)
    return {"numbers": len(search.x), "skipped": skipped, "render": _final(search, params.get("output_path"), int(params.get("samples", 32)))}


def handle_fit_motion_start(params):
    scene = _check_scene()
    frames = params.get("frames") or []
    if len(frames) < 2:
        return {"error": "Motion needs at least two reference frames."}
    for path in frames:
        if not os.path.isfile(path):
            return {"error": f"Reference frame not found: '{path}'. Nothing was changed."}
    first, step = int(params.get("frame_start", 1)), max(1, int(params.get("frame_step", 1)))
    numbers = [first + i * step for i in range(len(frames))]
    now = (scene.frame_start, scene.frame_end, scene.render.fps), scene.frame_current
    scene.frame_set(first)
    blocks = _moving_blocks(scene, params.get("animate") or [])
    before = {**_before(scene, blocks), "frames": now[0], "now": now[1]}
    before["actions"] = _take_over(scene, blocks)
    search = MotionFit(scene, blocks, frames, numbers, params.get("ignore") or ())
    _match_shape(scene, _load_picture(frames[0]))
    scene.frame_start, scene.frame_end = first, numbers[-1]
    if params.get("fps"):
        scene.render.fps = int(params["fps"])
    _SESSION.clear()
    _SESSION.update(kind="motion", search=search, work=search.run(), before=before, skipped=[], scene=scene.name, paused=None)
    return {"numbers": len(search.x), "frames": len(frames)}


def handle_fit_motion_finish(params):
    """Write the keyframes for every frame found so far."""
    session = _session()
    search = session["search"]
    if not any(search.states):
        return {"error": "No frame was matched yet. Give it more seconds."}
    paused = search.snapshot()
    now = search.scene.frame_current
    done = search.write_keys(bool(params.get("every_frame", False)))
    if search.stage != "done":
        session["paused"] = paused
        session["resume_frame"] = now
    return {"matched": len(done), "frames": len(search.pictures), "keys": search.keys, "renders": search.renders,
            "frame_db": [_db(c) for c in search.costs if c is not None], "last_frame": search.numbers[done[-1]]}


def handle_fit_frame(params):
    """Render one frame of the result at the size that scores compare."""
    session = _session()
    search = session["search"]
    search.scene.frame_set(int(params["frame"]))
    return {"render": _final(search, params.get("output_path"), int(params.get("samples", 32)))}


def handle_video_frames(params):
    """Cut a video into numbered pictures with Blender's own reader."""
    path = os.path.abspath(os.path.expanduser(str(params.get("path") or "")))
    if not os.path.isfile(path):
        return {"error": f"Video not found: '{path}'."}
    folder = params.get("folder") or tempfile.mkdtemp(prefix="openclaw_frames_")
    os.makedirs(folder, exist_ok=True)
    clip = bpy.data.movieclips.load(path)
    size, length, rate = tuple(clip.size), clip.frame_duration, clip.fps
    bpy.data.movieclips.remove(clip)
    if not length or not size[0]:
        return {"error": f"Blender cannot read '{os.path.basename(path)}' as a video."}
    first = min(max(1, int(params.get("first", 1))), length)
    every = max(1, int(params.get("every", 1)))
    count = min((length - first) // every + 1, int(params.get("limit", 120)))
    scene = bpy.data.scenes.new("OpenClaw_Frames")
    try:
        editor = scene.sequence_editor_create()
        strips = editor.strips if hasattr(editor, "strips") else editor.sequences
        render = scene.render
        scale = min(1.0, float(params.get("max_side", 960)) / max(size))
        render.resolution_x, render.resolution_y, render.resolution_percentage = (max(round(size[0] * scale), 4), max(round(size[1] * scale), 4), 100)
        strips.new_movie("clip", path, 1, 1, fit_method="FIT")  # fits to the size set above; otherwise a large video is cut off, not shrunk
        scene.view_settings.view_transform = "Standard"
        if hasattr(render.image_settings, "media_type"):
            render.image_settings.media_type = "IMAGE"
        render.image_settings.file_format, render.image_settings.color_mode = "PNG", "RGB"
        # One still at a time ignores the frame of a scene that is not the open one, and gives the first picture every time.
        scene.frame_start, scene.frame_step, scene.frame_end = first, every, first + (count - 1) * every
        render.filepath = os.path.join(folder, "cut_")
        bpy.ops.render.render(animation=True, scene=scene.name)
        files = []
        for i in range(count):
            files.append(os.path.join(folder, f"frame_{i + 1:04d}.png"))
            os.replace(render.frame_path(frame=first + i * every), files[-1])
    finally:
        bpy.data.scenes.remove(scene)
    return {"frames": files, "fps": rate, "video_frames": length, "size": list(size), "every": every}


def _before(scene, blocks):
    view = scene.view_settings
    return {"values": [row for b in blocks for row in b.state()], "view": (view.view_transform, view.look),
            "resolution": (scene.render.resolution_x, scene.render.resolution_y), "actions": []}


def _db(cost):
    return round(-10 * math.log10(max(cost, 1e-9)), 2)


def _session():
    if not _SESSION or bpy.data.scenes.get(_SESSION["scene"]) is None or bpy.context.scene.name != _SESSION["scene"]:
        _SESSION.clear()
        raise ValueError("No fit is running. Blender may have opened another file since. Start the fit again.")
    return _SESSION


def handle_fit_step(params):
    """Search for a few seconds and answer. After a finish, carries on from where the search was."""
    session = _session()
    search, until, done = session["search"], time.time() + min(float(params.get("seconds", SLICE)), 30), False
    if session["paused"] is not None:
        if session["kind"] == "motion":
            _take_over(search.scene, search.blocks)
            search.scene.frame_set(session["resume_frame"])
        search.restore(session["paused"])
        session["paused"] = None
    search.forget()
    with search.settings:
        while time.time() < until and not done:
            try:
                next(session["work"])
            except StopIteration:
                done = True
    return {"done": done, "stage": search.stage, "renders": search.renders}


def _final(search, path, samples):
    """A clean render of the scene as it stands, at the size that scores compare."""
    height, width = search.shape
    scale = min(1.0, 512 / max(width, height))
    path = path or os.path.join(tempfile.gettempdir(), f"openclaw_fit_result_{os.getpid()}.png")
    with search.settings:
        search.scene.cycles.use_denoising = True
        search.settings.shoot(max(round(width * scale), 8), max(round(height * scale), 8), samples, path)
    return path


def handle_fit_finish(params):
    """Leave the closest copy in the scene and render it for scoring, or put back what was there before the fit."""
    session = _session()
    search, scene = session["search"], bpy.context.scene
    if params.get("undo"):
        session["work"].close()
        _put_back(session)
        _SESSION.clear()
        return {"restored": True}
    if session["paused"] is None:
        with search.settings:
            session["paused"] = search.snapshot()
            for _ in search.remember():
                pass
            search.restore(search.best[1])
    view = scene.view_settings
    return {"render": _final(search, params.get("output_path"), int(params.get("samples", 64))), "renders": search.renders, "stage": search.stage,
            "values": _values(search.blocks), "view_transform": view.view_transform, "look": view.look, "skipped": session["skipped"]}


def _put_back(session):
    scene, before = bpy.context.scene, session["before"]
    for owner, action, slot in before["actions"]:
        if action is None:
            owner.animation_data_clear()
        else:
            owner.animation_data.action = action
            if slot is not None:
                owner.animation_data.action_slot = action.slots[slot]
    for owner, path, value in before["values"]:
        _write(owner, path, value)
    scene.view_settings.look = "None"
    scene.view_settings.view_transform, scene.view_settings.look = before["view"]
    scene.render.resolution_x, scene.render.resolution_y = before["resolution"]
    if "frames" in before:
        scene.frame_start, scene.frame_end, scene.render.fps = before["frames"]
        scene.frame_set(before["now"])
    bpy.context.view_layer.update()


MATCH_HANDLERS = {
    "light": handle_light,
    "color_management": handle_color_management,
    "fit_start": handle_fit_start,
    "fit_step": handle_fit_step,
    "fit_finish": handle_fit_finish,
    "fit_motion_start": handle_fit_motion_start,
    "fit_motion_finish": handle_fit_motion_finish,
    "fit_frame": handle_fit_frame,
    "video_frames": handle_video_frames,
}
