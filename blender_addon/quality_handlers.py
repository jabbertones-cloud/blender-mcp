"""Objective scene diagnostics and bounded product setup handlers.

This module is addon-only. It deliberately avoids arbitrary code execution and
keeps generated product-scene resources isolated from user-authored scene data.
"""
from __future__ import annotations

try:
    import bpy
    from mathutils import Vector
except ImportError:
    bpy = None  # type: ignore
    Vector = None  # type: ignore


DIAGNOSTICS_SCHEMA_VERSION = 2
MAX_DIAGNOSTIC_OBJECTS = 500
OWNER_KEY = "openclaw_owner"
OWNER_VALUE = "product_workflow"
ROLE_KEY = "openclaw_role"
PREVIOUS_CAMERA_KEY = "openclaw_previous_camera"


def _require_blender(operation: str):
    if bpy is None:
        raise RuntimeError(f"{operation} requires Blender")


def _vec(values):
    return [float(v) for v in values]


def _matrix(matrix):
    return [[float(value) for value in row] for row in matrix]


def _owned(obj, role: str | None = None) -> bool:
    if obj.get(OWNER_KEY) != OWNER_VALUE:
        return False
    return role is None or obj.get(ROLE_KEY) == role


def _tag(obj, role: str):
    obj[OWNER_KEY] = OWNER_VALUE
    obj[ROLE_KEY] = role


def _scene_collection(scene):
    """Use the scene root collection, never context-dependent active collection."""
    return scene.collection


def _remove_owned(scene, role: str):
    """Remove only this workflow's objects in this scene and clean orphan data."""
    removed = []
    for obj in list(scene.objects):
        if not _owned(obj, role):
            continue
        data = getattr(obj, "data", None)
        data_type = getattr(obj, "type", None)
        removed.append(obj.name)
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None and getattr(data, "users", 1) == 0:
            if data_type == "LIGHT":
                bpy.data.lights.remove(data)
            elif data_type == "CAMERA":
                bpy.data.cameras.remove(data)
    return removed


def _evaluated_object(obj):
    try:
        depsgraph = bpy.context.evaluated_depsgraph_get()
        return obj.evaluated_get(depsgraph)
    except Exception:
        return obj


def _object_center_world(obj):
    """Return evaluated world-space bounding-box center, falling back to origin."""
    evaluated = _evaluated_object(obj)
    try:
        corners = [evaluated.matrix_world @ Vector(corner) for corner in evaluated.bound_box]
        if corners:
            return sum(corners, Vector()) / len(corners)
    except Exception:
        pass
    return evaluated.matrix_world.translation.copy()


def _material_names(obj):
    slots = getattr(obj, "material_slots", None) or []
    return [slot.material.name for slot in slots if getattr(slot, "material", None)]


def _object_snapshot(obj):
    evaluated = _evaluated_object(obj)
    matrix = evaluated.matrix_world
    return {
        "name": obj.name,
        "type": obj.type,
        "location_world": _vec(matrix.translation),
        "matrix_world": _matrix(matrix),
        "rotation_euler_local": _vec(obj.rotation_euler),
        "scale_local": _vec(obj.scale),
        "dimensions_evaluated": _vec(evaluated.dimensions),
        "materials": _material_names(obj),
        "parent": obj.parent.name if obj.parent else None,
        "owned": _owned(obj),
        "role": obj.get(ROLE_KEY) if _owned(obj) else None,
    }


def handle_scene_diagnostics(params):
    _require_blender("scene_diagnostics")
    scene = bpy.context.scene
    requested_limit = int(params.get("object_limit", MAX_DIAGNOSTIC_OBJECTS))
    object_limit = max(1, min(requested_limit, MAX_DIAGNOSTIC_OBJECTS))
    all_objects = sorted(list(scene.objects), key=lambda obj: obj.name)
    truncated = len(all_objects) > object_limit
    listed = all_objects[:object_limit]
    objects = [_object_snapshot(obj) for obj in listed]

    camera_obj = scene.camera or next((obj for obj in scene.objects if obj.type == "CAMERA"), None)
    camera = None
    if camera_obj is not None:
        data = camera_obj.data
        dof = getattr(data, "dof", None)
        camera = {
            "name": camera_obj.name,
            "location_world": _vec(camera_obj.matrix_world.translation),
            "matrix_world": _matrix(camera_obj.matrix_world),
            "rotation_euler_local": _vec(camera_obj.rotation_euler),
            "lens_mm": float(getattr(data, "lens", 0.0)),
            "clip_start": float(getattr(data, "clip_start", 0.0)),
            "clip_end": float(getattr(data, "clip_end", 0.0)),
            "dof_enabled": bool(getattr(dof, "use_dof", False)) if dof else False,
            "focus_object": getattr(getattr(dof, "focus_object", None), "name", None) if dof else None,
            "focus_distance": float(getattr(dof, "focus_distance", 0.0)) if dof else None,
            "aperture_fstop": float(getattr(dof, "aperture_fstop", 0.0)) if dof else None,
            "owned": _owned(camera_obj),
            "role": camera_obj.get(ROLE_KEY) if _owned(camera_obj) else None,
        }

    lights = []
    for obj in sorted((obj for obj in scene.objects if obj.type == "LIGHT"), key=lambda obj: obj.name):
        data = obj.data
        lights.append({
            "name": obj.name,
            "type": str(getattr(data, "type", "")),
            "energy": float(getattr(data, "energy", 0.0)),
            "color": _vec(getattr(data, "color", (1.0, 1.0, 1.0))),
            "location_world": _vec(obj.matrix_world.translation),
            "matrix_world": _matrix(obj.matrix_world),
            "rotation_euler_local": _vec(obj.rotation_euler),
            "owned": _owned(obj),
            "role": obj.get(ROLE_KEY) if _owned(obj) else None,
        })

    world = scene.world
    world_info = {
        "present": world is not None,
        "name": world.name if world else None,
        "uses_nodes": bool(getattr(world, "use_nodes", False)) if world else False,
        "environment_textures": [],
    }
    if world and world.use_nodes and world.node_tree:
        world_info["environment_textures"] = [
            node.image.filepath
            for node in world.node_tree.nodes
            if getattr(node, "type", "") == "TEX_ENVIRONMENT" and getattr(node, "image", None)
        ]

    render = scene.render
    cycles = getattr(scene, "cycles", None)
    image_settings = getattr(render, "image_settings", None)
    return {
        "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
        "scene": scene.name,
        "frame_current": int(scene.frame_current),
        "frame_start": int(scene.frame_start),
        "frame_end": int(scene.frame_end),
        "object_count": len(all_objects),
        "object_limit": object_limit,
        "objects_listed": len(objects),
        "objects_truncated": truncated,
        "objects": objects,
        "camera_present": camera is not None,
        "camera": camera,
        "previous_camera": scene.get(PREVIOUS_CAMERA_KEY),
        "light_count": len(lights),
        "lights": lights,
        "world": world_info,
        "render": {
            "engine": str(getattr(render, "engine", "")),
            "resolution_x": int(getattr(render, "resolution_x", 0)),
            "resolution_y": int(getattr(render, "resolution_y", 0)),
            "resolution_percentage": int(getattr(render, "resolution_percentage", 0)),
            "film_transparent": bool(getattr(render, "film_transparent", False)),
            "filepath": str(getattr(render, "filepath", "")),
            "file_format": str(getattr(image_settings, "file_format", "")) if image_settings else None,
            "samples": int(getattr(cycles, "samples", 0)) if cycles else None,
        },
    }


LIGHTING_DEFS = {
    "product_studio": {"lights": [
        {"name": "Key", "type": "AREA", "loc": (3, -4, 5), "rot": (50, 0, 25), "energy": 600, "size": 2.0},
        {"name": "Fill", "type": "AREA", "loc": (-3, -2, 3), "rot": (35, 0, -40), "energy": 250, "size": 3.0},
        {"name": "Back", "type": "AREA", "loc": (0, 3, 4), "rot": (-20, 0, 180), "energy": 350, "size": 1.5},
    ]},
    "dramatic": {"lights": [
        {"name": "Key", "type": "SPOT", "loc": (2, -3, 4), "rot": (45, 0, 30), "energy": 1000, "size": 0.5, "spot_size": 45},
        {"name": "Rim", "type": "AREA", "loc": (-2, 3, 3), "rot": (-30, 0, -145), "energy": 800, "size": 1.0},
    ]},
    "soft_box": {"lights": [
        {"name": "Top", "type": "AREA", "loc": (0, 0, 5), "rot": (0, 0, 0), "energy": 800, "size": 4.0},
        {"name": "Front", "type": "AREA", "loc": (0, -4, 2), "rot": (75, 0, 0), "energy": 300, "size": 3.0},
    ]},
}


def _fcurves(id_data):
    """F-curves of an object or datablock: legacy actions (4.x) and layered actions (5.x)."""
    action = id_data.animation_data.action if id_data.animation_data else None
    if action is None:
        return []
    if hasattr(action, "fcurves"):
        return list(action.fcurves)
    return [fc for layer in action.layers for strip in layer.strips for bag in strip.channelbags for fc in bag.fcurves]


def _set_product_world(scene, params, rig):
    """HDRI beats gradient beats the rig's plain colour. Reuses the scene's world."""
    import math
    import os
    hdri = params.get("hdri_path")
    if hdri and not os.path.isfile(hdri):
        raise ValueError(f"HDRI file not found: {hdri}. Pass an existing .hdr or .exr path, or leave hdri_path out.")
    if not (hdri or params.get("gradient_bg") or rig.get("world")):
        return None
    world = scene.world or bpy.data.worlds.new("World")
    scene.world = world
    world.use_nodes = True
    tree = world.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputWorld")
    background = tree.nodes.new("ShaderNodeBackground")
    background.name = "Background"
    tree.links.new(background.outputs["Background"], out.inputs["Surface"])
    if hdri or params.get("gradient_bg"):
        coords = tree.nodes.new("ShaderNodeTexCoord")
        mapping = tree.nodes.new("ShaderNodeMapping")
        tree.links.new(coords.outputs["Generated"], mapping.inputs["Vector"])
    if hdri:
        mapping.inputs["Rotation"].default_value[2] = math.radians(float(params.get("hdri_rotation") or 0))
        image = tree.nodes.new("ShaderNodeTexEnvironment")
        image.image = bpy.data.images.load(hdri, check_existing=True)
        tree.links.new(mapping.outputs["Vector"], image.inputs["Vector"])
        tree.links.new(image.outputs["Color"], background.inputs["Color"])
        background.inputs["Strength"].default_value = float(params.get("hdri_strength", 1.5))
        return "hdri"
    if params.get("gradient_bg"):
        mapping.inputs["Rotation"].default_value[1] = math.radians(90)  # run the gradient bottom to top
        gradient = tree.nodes.new("ShaderNodeTexGradient")
        ramp = tree.nodes.new("ShaderNodeValToRGB")
        bottom, top = params.get("gradient_bottom") or [1.0, 1.0, 1.0], params.get("gradient_top") or [0.88, 0.90, 0.92]
        ramp.color_ramp.elements[0].color = (*bottom[:3], 1.0)
        ramp.color_ramp.elements[1].color = (*top[:3], 1.0)
        tree.links.new(mapping.outputs["Vector"], gradient.inputs["Vector"])
        tree.links.new(gradient.outputs["Color"], ramp.inputs[0])
        tree.links.new(ramp.outputs["Color"], background.inputs["Color"])
        return "gradient"
    background.inputs["Color"].default_value = (*rig["world"][:3], 1.0)
    background.inputs["Strength"].default_value = float(rig.get("world_str", 1.0))
    return "color"


def handle_product_lighting(params):
    import math
    _require_blender("product_lighting")
    scene = bpy.context.scene
    preset = str(params.get("preset", "product_studio"))
    # The server sends the rig for every advertised preset, so presets live in one place.
    definition = params.get("definition") or LIGHTING_DEFS.get(preset)
    if definition is None:
        raise ValueError(f"Unknown lighting preset '{preset}'. This add-on has {sorted(LIGHTING_DEFS)}; "
                         f"update the add-on with setup.sh if the server offers more.")
    world = _set_product_world(scene, params, definition)
    _remove_owned(scene, "product_light")
    _remove_owned(scene, "product_shadow_catcher")
    created = []
    collection = _scene_collection(scene)
    for light_def in definition["lights"]:
        data = bpy.data.lights.new(name=f"OpenClaw_{light_def['name']}", type=light_def["type"])
        data.energy = light_def["energy"]
        if light_def.get("color"):
            data.color = light_def["color"][:3]
        if "size" in light_def and hasattr(data, "size"):
            data.size = light_def["size"]
        if "spot_size" in light_def and hasattr(data, "spot_size"):
            data.spot_size = math.radians(light_def["spot_size"])
        obj = bpy.data.objects.new(name=f"OpenClaw_{light_def['name']}", object_data=data)
        _tag(obj, "product_light")
        collection.objects.link(obj)
        obj.location = light_def["loc"]
        if "rot" in light_def:
            obj.rotation_euler = [math.radians(value) for value in light_def["rot"]]
        else:
            obj.rotation_euler = (-Vector(light_def["loc"])).to_track_quat("-Z", "Y").to_euler()
        created.append(obj.name)
    catcher = None
    if params.get("shadow_catcher"):
        floor = min(((obj.matrix_world @ Vector(c)).z for obj in scene.objects if obj.type == "MESH" and obj.visible_get()
                     for c in obj.bound_box), default=0.0)
        mesh = bpy.data.meshes.new("OpenClaw_Shadow_Catcher")
        mesh.from_pydata([(-10, -10, 0), (10, -10, 0), (10, 10, 0), (-10, 10, 0)], [], [(0, 1, 2, 3)])
        obj = bpy.data.objects.new("OpenClaw_Shadow_Catcher", mesh)
        _tag(obj, "product_shadow_catcher")
        collection.objects.link(obj)
        obj.location.z = floor - 0.001
        obj.is_shadow_catcher = True
        catcher = obj.name
    return {"status": "ok", "preset": preset, "lights": created, "world": world, "shadow_catcher": catcher,
            "ownership": OWNER_VALUE}


CAMERA_STYLES = ("turntable", "hero_reveal", "detail_orbit", "still")


def handle_product_camera(params):
    import math
    _require_blender("product_camera")
    scene = bpy.context.scene
    target_name = str(params.get("target_object", ""))
    target_obj = bpy.data.objects.get(target_name) if target_name else None
    if target_name and target_obj is None:
        raise ValueError(f"Target object not found: {target_name}")
    style = params.get("style", "turntable")
    if style not in CAMERA_STYLES:
        raise ValueError(f"Unknown camera style '{style}'. Use one of {list(CAMERA_STYLES)}.")

    frames = int(params.get("frames", 120))
    distance = float(params.get("camera_distance", 4.0))
    height = float(params.get("camera_height", 1.2))
    focal = float(params.get("focal_length", 50.0))
    fstop = float(params.get("f_stop", 2.8))
    use_dof = bool(params.get("use_dof", True))
    fps = int(params.get("fps", 24))
    if frames < 2 or distance <= 0 or focal <= 0 or fstop <= 0 or fps <= 0:
        raise ValueError("Invalid camera setup: frames must be 2 or more; distance, focal_length, f_stop and fps above 0.")

    previous_active = scene.camera
    if previous_active is not None and not _owned(previous_active, "product_camera"):
        scene[PREVIOUS_CAMERA_KEY] = previous_active.name
    previous_camera = scene.get(PREVIOUS_CAMERA_KEY)
    _remove_owned(scene, "product_camera")
    _remove_owned(scene, "product_camera_target")

    # The move: start and end distance, lens and orbit angle for each style.
    start = (float(params.get("start_distance") or distance), float(params.get("start_focal") or focal), 0.0)
    end = (float(params.get("end_distance") or distance), float(params.get("end_focal") or focal), 0.0)
    ease = "BEZIER"
    if style == "turntable":
        end, ease = (end[0], end[1], 360.0), "LINEAR"
    elif style == "still":  # orbit_angle turns the view: 0 is the front, 90 the right side
        start = end = (distance, focal, float(params.get("orbit_angle") or 0.0))
    elif style == "hero_reveal":
        start = (float(params.get("start_distance") or distance * 2), float(params.get("start_focal") or focal * 0.7), 0.0)
    else:
        end = (float(params.get("end_distance") or distance * 0.6), end[1], float(params.get("orbit_angle") or 120.0))

    if style != "still":
        scene.render.fps = fps
        scene.frame_start = 1
        scene.frame_end = frames
    collection = _scene_collection(scene)
    cam_data = bpy.data.cameras.new("OpenClaw_Product_Camera")
    cam_data.dof.use_dof = use_dof
    cam_data.dof.aperture_fstop = fstop
    if target_obj:
        cam_data.dof.focus_object = target_obj
    cam_obj = bpy.data.objects.new("OpenClaw_Product_Camera", cam_data)
    _tag(cam_obj, "product_camera")
    collection.objects.link(cam_obj)
    scene.camera = cam_obj

    # The camera hangs off an empty at the target's centre; turning the empty orbits the camera.
    target = bpy.data.objects.new("OpenClaw_Product_Target", None)
    _tag(target, "product_camera_target")
    collection.objects.link(target)
    if target_obj:
        target.location = _object_center_world(target_obj)
    cam_obj.parent = target
    constraint = cam_obj.constraints.new("TRACK_TO")
    constraint.target = target
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"
    # A turntable's last frame stops one step short of 360 degrees so the loop has no doubled frame.
    last_key = frames + 1 if style == "turntable" else frames
    for frame, (dist, lens, angle) in ((1, start), (last_key, end)):
        cam_obj.location = (0.0, -dist, height)
        cam_obj.keyframe_insert("location", frame=frame)
        cam_data.lens = lens
        cam_data.keyframe_insert("lens", frame=frame)
        target.rotation_euler = (0.0, 0.0, math.radians(angle))
        target.keyframe_insert("rotation_euler", index=2, frame=frame)
    for datablock in (cam_obj, cam_data, target):
        for curve in _fcurves(datablock):
            for key in curve.keyframe_points:
                key.interpolation = ease

    # Prove the shot moves before calling it done.
    path = []
    for frame in (1, (1 + frames) // 2, frames):
        scene.frame_set(frame)
        path.append((_vec(cam_obj.matrix_world.translation), round(cam_data.lens, 3)))
    if style != "still" and max((Vector(p[0]) - Vector(path[0][0])).length for p in path) < 1e-4 and len({p[1] for p in path}) == 1:
        raise RuntimeError(f"Camera style '{style}' produced no motion. Give different start and end distances, "
                           f"focal lengths or an orbit_angle.")
    scene.frame_set(frames if style == "hero_reveal" else 1)  # a still then shows the composed frame
    return {
        "status": "ok",
        "camera": cam_obj.name,
        "style": style,
        "frames": frames,
        "camera_path_world": [p[0] for p in path],
        "lens_path_mm": [p[1] for p in path],
        "previous_camera": previous_camera,
        "target": target_name or None,
        "target_world": _vec(target.location),
        "ownership": OWNER_VALUE,
    }


def _set_bsdf_input(bsdf, name_4x, value, name_3x=None):
    """Set a Principled BSDF input, tolerating Blender 3.x/4.x renames."""
    if name_4x in bsdf.inputs:
        bsdf.inputs[name_4x].default_value = value
    elif name_3x and name_3x in bsdf.inputs:
        bsdf.inputs[name_3x].default_value = value


def handle_product_material(params):
    """Create (or adopt) a Principled-BSDF product material and assign it.

    Ported from the bridge's native implementation; generated materials are
    tagged with this workflow's ownership key so later passes can tell
    workflow-owned resources apart from user-authored scene data.
    """
    _require_blender("product_material")
    obj_name = params.get("object_name")
    if not obj_name:
        return {"error": "object_name is required"}
    obj = bpy.data.objects.get(obj_name)
    if not obj:
        return {"error": f"Object {obj_name} not found"}

    # One material per object by default, so a second product does not repaint the first.
    mat_name = params.get("material_name") or f"Product_{params.get('preset') or 'Material'}_{obj_name}"
    mat = bpy.data.materials.get(mat_name)
    if not mat:
        mat = bpy.data.materials.new(name=mat_name)

    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    bsdf = nodes.get("Principled BSDF")
    if not bsdf:
        return {"error": "Material does not have Principled BSDF"}

    if "color" in params:
        bsdf.inputs["Base Color"].default_value = params["color"]
    if "roughness" in params:
        bsdf.inputs["Roughness"].default_value = params["roughness"]
    if "metallic" in params:
        bsdf.inputs["Metallic"].default_value = params["metallic"]
    if "transmission" in params:
        _set_bsdf_input(bsdf, "Transmission Weight", params["transmission"], "Transmission")
    if "ior" in params:
        bsdf.inputs["IOR"].default_value = params["ior"]
    if "specular_tint" in params:  # the colour a metal keeps at grazing angles
        bsdf.inputs["Specular Tint"].default_value = params["specular_tint"]
    if "coat_weight" in params:
        _set_bsdf_input(bsdf, "Coat Weight", params["coat_weight"])
    if "coat_roughness" in params:
        _set_bsdf_input(bsdf, "Coat Roughness", params["coat_roughness"])
    if "subsurface" in params:
        _set_bsdf_input(bsdf, "Subsurface Weight", params["subsurface"], "Subsurface")

    if params.get("add_imperfections"):
        tc = nodes.new("ShaderNodeTexCoord")
        tc.location = (-800, 0)
        fp = nodes.new("ShaderNodeTexNoise")
        fp.location = (-600, 100)
        fp.inputs["Scale"].default_value = 800
        fp.inputs["Detail"].default_value = 8
        fp_s = nodes.new("ShaderNodeMath")
        fp_s.location = (-400, 100)
        fp_s.operation = "MULTIPLY"
        fp_s.inputs[1].default_value = 0.06  # half a point more roughness would turn chrome into plaster
        fp_a = nodes.new("ShaderNodeMath")
        fp_a.location = (-200, 100)
        fp_a.operation = "ADD"
        fp_a.inputs[1].default_value = params.get("roughness", 0.15)

        links = mat.node_tree.links
        links.new(tc.outputs["Object"], fp.inputs["Vector"])
        links.new(fp.outputs["Fac"], fp_s.inputs[0])
        links.new(fp_s.outputs["Value"], fp_a.inputs[0])
        links.new(fp_a.outputs["Value"], bsdf.inputs["Roughness"])

    _tag(mat, "product_material")

    if not obj.data.materials:
        obj.data.materials.append(mat)
    else:
        obj.data.materials[0] = mat

    return {
        "status": "ok",
        "material": mat.name,
        "object": obj.name,
        "ownership": OWNER_VALUE,
    }


def handle_product_render_setup(params):
    """Configure bounded render settings for product shots.

    Ported from the bridge's native implementation: allowlisted engines,
    fixed quality/resolution maps, Cycles tuning, and an optional
    bloom/vignette compositor chain.
    """
    _require_blender("product_render_setup")
    scene = bpy.context.scene

    engine = params.get("engine", "CYCLES").upper()
    if engine not in ["CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"]:
        return {"error": f"Engine {engine} not allowed"}
    scene.render.engine = engine

    QUALITY_MAP = {
        "fast": {"samples": 128, "bounces": 6, "threshold": 0.1},
        "balanced": {"samples": 256, "bounces": 8, "threshold": 0.05},
        "premium": {"samples": 512, "bounces": 12, "threshold": 0.01},
    }

    RES_MAP = {
        "720p": (1280, 720), "1080p": (1920, 1080), "4k": (3840, 2160),
        "square_1080": (1080, 1080), "vertical": (1080, 1920), "instagram": (1080, 1350),
    }

    q = QUALITY_MAP.get(params.get("quality", "balanced"), QUALITY_MAP["balanced"])
    w, h = RES_MAP.get(params.get("resolution", "1080p"), RES_MAP["1080p"])

    if engine == "CYCLES":
        scene.cycles.device = "GPU"
        scene.cycles.samples = q["samples"]
        scene.cycles.preview_samples = 64
        scene.cycles.use_adaptive_sampling = True
        scene.cycles.adaptive_threshold = q["threshold"]
        scene.cycles.use_denoising = True
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
        scene.cycles.max_bounces = q["bounces"]
        scene.cycles.diffuse_bounces = 3
        scene.cycles.glossy_bounces = 4
        scene.cycles.transmission_bounces = 8
        scene.cycles.volume_bounces = 0
        scene.cycles.caustics_reflective = False
        scene.cycles.caustics_refractive = False
        scene.render.use_persistent_data = True

    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = bool(params.get("transparent_bg", True))

    try:
        scene.view_settings.view_transform = "AgX"
        scene.view_settings.look = "AgX - Punchy"
    except Exception:
        scene.view_settings.view_transform = "Filmic"
        scene.view_settings.look = "Medium High Contrast"

    scene.render.image_settings.file_format = params.get("output_format", "PNG")
    scene.render.image_settings.color_mode = "RGBA"

    if "output_path" in params:
        scene.render.filepath = params["output_path"]

    # Blender 5 uses compositing_node_group; 4.x uses scene.node_tree.
    try:
        from .product_compositor import configure_product_compositor
    except ImportError:
        from product_compositor import configure_product_compositor
    compositor = configure_product_compositor(scene, bool(params.get("bloom", True)),
                                              bool(params.get("vignette", True)))
    return {**compositor, "ownership": OWNER_VALUE}


def handle_scene_health(params):
    """Pre-flight health report for the artist's real files.

    Her scenes link (never pack) label textures with relative paths, depend
    on per-version addon state, and span Blender 3.3-5.1 file formats, so a
    scene that "opened fine" can still be missing its labels, its HDRI, or
    the addon that owns its node groups. This is the report_missing_files /
    find_missing_files pre-flight from the production workflow, as data:
    run it on open, before render, and before export. Read-only.
    """
    _require_blender("scene_health")
    import os

    scene = bpy.context.scene

    def _external_status(datablocks, kind):
        rows = []
        for block in datablocks:
            filepath = getattr(block, "filepath", "") or ""
            packed = bool(getattr(block, "packed_file", None))
            absolute = bpy.path.abspath(filepath) if filepath else ""
            exists = bool(absolute) and os.path.exists(absolute)
            rows.append({
                "kind": kind,
                "name": block.name,
                "filepath": filepath,
                "packed": packed,
                "exists_on_disk": exists,
                "missing": bool(filepath) and not packed and not exists,
            })
        return rows

    external = []
    external += _external_status(bpy.data.images, "image")
    external += _external_status(bpy.data.fonts, "font")
    external += _external_status(bpy.data.libraries, "library")
    external += _external_status(getattr(bpy.data, "sounds", []), "sound")
    external += _external_status(getattr(bpy.data, "movieclips", []), "movieclip")
    missing = [row for row in external if row["missing"]]

    enabled_addons = []
    try:
        import addon_utils
        for module in addon_utils.modules():
            name = getattr(module, "__name__", "")
            if name and addon_utils.check(name)[1]:
                enabled_addons.append(name)
    except Exception:
        pass

    non_uniform_scale = [
        obj.name for obj in scene.objects
        if obj.type == "MESH" and len({round(float(v), 4) for v in obj.scale}) > 1
    ]
    duplicate_names = sorted(
        obj.name for obj in scene.objects if "." in obj.name and obj.name.rsplit(".", 1)[-1].isdigit()
    )

    version = tuple(int(v) for v in bpy.app.version)
    return {
        "blender_version": ".".join(str(v) for v in version),
        "python_version": ".".join(str(v) for v in __import__("sys").version_info[:3]),
        "engine_id": scene.render.engine,
        "eevee_engine_id_for_this_version": (
            "BLENDER_EEVEE" if version >= (5, 0, 0) or version < (4, 2, 0) else "BLENDER_EEVEE_NEXT"
        ),
        "has_compositing_node_group": hasattr(scene, "compositing_node_group"),
        "saved_with_version": ".".join(str(v) for v in bpy.data.version),
        "filepath": bpy.data.filepath,
        "external_files": external,
        "missing_files": missing,
        "missing_count": len(missing),
        "linked_libraries": [
            {"name": lib.name, "filepath": lib.filepath} for lib in bpy.data.libraries
        ],
        "enabled_addons": sorted(enabled_addons),
        "non_uniform_scale_objects": non_uniform_scale,
        "duplicate_suffix_objects": duplicate_names,
        "remediation": (
            "For missing files: bpy.ops.file.find_missing_files(directory=<folder>) "
            "then make paths relative; pack with bpy.ops.file.pack_all() before handoff. "
            "Packing cannot resurrect a file that is actually gone."
        ) if missing else "No missing external files detected.",
    }


QUALITY_HANDLERS = {
    "scene_health": handle_scene_health,
    "scene_diagnostics": handle_scene_diagnostics,
    "product_lighting": handle_product_lighting,
    "product_camera": handle_product_camera,
    "product_material": handle_product_material,
    "product_render_setup": handle_product_render_setup,
}

def handle_fcurve_edit(params):
    """Fine-tune animation F-curves for professional easing natively without execute_python."""
    obj_name = params.get("object_name")
    obj = bpy.data.objects.get(obj_name)
    if not obj or not obj.animation_data or not obj.animation_data.action:
        return {"error": f"Object '{obj_name}' has no animation data or action"}

    data_path = params.get("data_path", "")
    index = params.get("index", -1)
    interpolation = params.get("interpolation", "BEZIER")
    easing = params.get("easing")
    handle_type = params.get("handle_type")

    modified = 0
    fcurves = _fcurves(obj)
    for fc in fcurves:
        if data_path in fc.data_path:
            if index == -1 or fc.array_index == index:
                for kf in fc.keyframe_points:
                    kf.interpolation = interpolation
                    if easing:
                        try:
                            kf.easing = easing
                        except Exception:
                            pass
                    if handle_type:
                        try:
                            kf.handle_left_type = handle_type
                            kf.handle_right_type = handle_type
                        except Exception:
                            pass
                    modified += 1

    if not modified:
        channels = sorted({f"{fc.data_path}[{fc.array_index}]" for fc in fcurves})
        return {"error": f"No keyframes matched data_path '{data_path}' index {index}. Nothing was changed. "
                         f"'{obj_name}' has {channels}."}

    return {
        "status": "ok",
        "object": obj_name,
        "keyframes_modified": modified,
        "interpolation": interpolation,
        "easing": easing,
        "handle_type": handle_type
    }

QUALITY_HANDLERS["fcurve_edit"] = handle_fcurve_edit
