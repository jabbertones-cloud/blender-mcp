#!/usr/bin/env python3
"""Use the MCP the way a model does, in a real Blender, and look at what Blender really holds afterwards.

There are no fixtures and no stand-ins: the guided server runs as its own process over stdio, the add-on runs inside
Blender, and each result is read from bpy, not from what the tool said. Takes about a minute.

    python scripts/live_checks.py                     # with Blender's own `bpy` package installed
    blender -b --factory-startup --python scripts/live_checks.py -- --server-python .venv/bin/python
    ... --repo PATH          check another checkout
    ... --only NAME          run the checks whose name contains NAME
    ... --part 1 --parts 3   share the checks between three processes
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

import bpy
from mathutils import Vector

CHECKS = []


def check(function):
    CHECKS.append(function)
    return function


class Session:
    """One guided MCP server process, spoken to in plain JSON-RPC."""

    def __init__(self, python: str, repo: Path, port: int, env: dict | None = None, entry: str = "blender_mcp_guided.py", wrap: str = "input"):
        self.process = subprocess.Popen(
            [python, str(repo / "server" / entry)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=repo, env={**os.environ, "OPENCLAW_PORT": str(port), "BLENDER_PORT": str(port), **(env or {})})
        self.count, self.last_chars, self.last_images, self.wrap = 0, 0, [], wrap
        self._send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "live-checks", "version": "1"}})
        self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _write(self, message):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def _send(self, method, params):
        self.count += 1
        self._write({"jsonrpc": "2.0", "id": self.count, "method": method, "params": params})
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError("The MCP server stopped. Start it by hand to see why: python server/blender_mcp_guided.py")
            message = json.loads(line)
            if message.get("id") == self.count:
                return message.get("result") or {"content": [{"type": "text", "text": json.dumps(message)}]}

    def tool(self, name, **arguments):
        content = self._send("tools/call", {"name": name, "arguments": {self.wrap: arguments}})["content"]
        texts = [part["text"] for part in content if part["type"] == "text"]
        self.last_images = [part["data"] for part in content if part["type"] == "image"]
        self.last_chars = sum(map(len, texts))
        try:
            return json.loads(texts[0])
        except (ValueError, IndexError):
            return {"status": "crashed", "error": " ".join(texts)[:300]}

    def run(self, key, **arguments):
        return self.tool("execute_capability", key=key, arguments=arguments)

    def close(self):
        self.process.kill()


class Lab:
    def __init__(self, options):
        self.options, self.jobs, self.folder = options, queue.Queue(), Path(tempfile.mkdtemp(prefix="blender-mcp-checks-"))
        self.mcp: Session | None = None

    def blender(self, function):
        """Run `function` on Blender's main thread and return its value: this is the truth each check compares with."""
        box, done = {}, threading.Event()

        def job():
            try:
                box["value"] = function()
            except Exception as exc:  # shown by the check that asked
                box["error"] = exc
            done.set()

        self.jobs.put(job)
        done.wait(120)
        if "error" in box:
            raise box["error"]
        return box["value"]

    def reset(self):
        def job():
            bpy.ops.wm.read_factory_settings(use_empty=False)
            scene = bpy.context.scene
            scene.render.engine = "CYCLES"
            scene.cycles.samples = 2
            scene.render.resolution_x, scene.render.resolution_y = 96, 54
        self.blender(job)

    def path(self, name):
        return str(self.folder / name)


def principled(name):
    return next(n for n in bpy.data.objects[name].active_material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")


def track(name, frames):
    scene, out = bpy.context.scene, []
    for frame in frames:
        scene.frame_set(frame)
        out.append([round(v, 3) for v in bpy.data.objects[name].matrix_world.translation])
    return out


def expect(condition, fix):
    if not condition:
        raise AssertionError(fix)


def film_with_a_known_camera(clip, still, last):
    """Render a clip of a moving camera, and one of a camera that stands still. Returns where the first one stood in each frame."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    spots = bpy.data.materials.new("Spots")
    spots.use_nodes = True
    nodes, links = spots.node_tree.nodes, spots.node_tree.links
    cells, where = nodes.new("ShaderNodeTexVoronoi"), nodes.new("ShaderNodeNewGeometry")
    cells.inputs["Scale"].default_value = 7
    links.new(where.outputs["Position"], cells.inputs["Vector"])
    links.new(cells.outputs["Color"], nodes["Principled BSDF"].inputs["Base Color"])
    bpy.ops.mesh.primitive_plane_add(size=14)
    for i in range(5):
        bpy.ops.mesh.primitive_cube_add(size=1, location=(i * 1.3 - 2.6, (i * 7) % 3 - 0.5, 0.5), rotation=(0, 0, i))
    for obj in scene.objects:
        obj.data.materials.append(spots)
    scene.world = bpy.data.worlds.new("Day")
    scene.world.use_nodes = True
    next(n for n in scene.world.node_tree.nodes if n.type == "BACKGROUND").inputs["Color"].default_value = (1, 1, 1, 1)
    camera = bpy.data.objects.new("Truth", bpy.data.cameras.new("Truth"))
    scene.collection.objects.link(camera)
    scene.camera, camera.data.lens = camera, 32
    path = []
    for frame in range(1, last + 1):
        t = (frame - 1) / (last - 1)
        camera.location = (-2.5 + 3.5 * t, -6 + t * t, 1.6 + 0.8 * t)
        camera.rotation_euler = (Vector((0, 0.5, 0.4)) - camera.location).to_track_quat("-Z", "Y").to_euler()
        camera.keyframe_insert("location", frame=frame)
        camera.keyframe_insert("rotation_euler", frame=frame)
        path.append(camera.location.copy())
    render = scene.render
    render.engine, scene.cycles.samples, scene.cycles.use_denoising = "CYCLES", 4, False
    render.resolution_x, render.resolution_y, scene.frame_end = 640, 360, last
    if hasattr(render.image_settings, "media_type"):
        render.image_settings.media_type = "VIDEO"
    render.image_settings.file_format = "FFMPEG"
    render.ffmpeg.format, render.ffmpeg.codec, render.ffmpeg.constant_rate_factor = "MPEG4", "H264", "HIGH"
    render.filepath = clip
    bpy.ops.render.render(animation=True)
    camera.animation_data_clear()
    render.filepath, scene.frame_end = still, 6
    bpy.ops.render.render(animation=True)
    return path


# ── Calls that said "ok" and did nothing ────────────────────────────────────

@check
def material_presets_differ(lab):
    seen = {}
    for preset in ("polished_chrome", "clear_glass", "rubber_matte", "gold"):
        lab.mcp.run("product.material", object_name="Cube", preset=preset)
        seen[preset] = lab.blender(lambda: tuple(round(float(v), 2) for v in (
            *principled("Cube").inputs["Base Color"].default_value[:3], principled("Cube").inputs["Metallic"].default_value,
            principled("Cube").inputs["Roughness"].default_value, principled("Cube").inputs["Transmission Weight"].default_value)))
    expect(len(set(seen.values())) == 4, f"Presets give the same material {seen}: resolve the preset in capability_executor._material_arguments.")


@check
def metals_have_measured_colours(lab):
    """Reflectance measured by Johnson & Christy and by McPeak (refractiveindex.info), as linear sRGB. Not the table the MCP reads."""
    measured = {"gold": (1.0, 0.76, 0.35), "copper": (1.0, 0.66, 0.54), "polished_chrome": (0.60, 0.60, 0.60), "Silver": (0.99, 0.99, 0.98)}
    for preset, want in measured.items():
        result = lab.mcp.run("product.material", object_name="Cube", preset=preset)
        got = lab.blender(lambda: tuple(principled("Cube").inputs["Base Color"].default_value[:3]))
        expect(max(abs(a - b) for a, b in zip(got, want)) < 0.12, f"{preset} is {[round(v, 2) for v in got]}, measured {want} ({result.get('error')}): "
                                                                  "take it from config/measured-materials.json.")
    lab.mcp.run("product.material", object_name="Cube", preset="Chromium", add_imperfections=True)
    edge = lab.blender(lambda: principled("Cube").inputs["Specular Tint"].default_value[0])
    expect(edge < 0.9, f"The measured edge colour never reached Blender (tint {edge}): set it in quality_handlers.handle_product_material.")


@check
def procedural_materials_show(lab):
    for preset in ("wood", "marble", "concrete", "fabric", "metal"):
        result = lab.mcp.run("material.procedural", object_name="Cube", preset=preset, color1=[0.5, 0.3, 0.1], roughness=0.4)
        name, slots = lab.blender(lambda: (bpy.data.objects["Cube"].active_material.name, len(bpy.data.objects["Cube"].material_slots)))
        expect(name == (result.get("result") or {}).get("material") and slots == 1, f"{preset}: the cube still shows '{name}' in {slots} slots ({result.get('error')}): put the new material in the first slot.")
    missing = lab.mcp.run("material.procedural", object_name="Nobody", preset="wood")
    expect(missing.get("error"), "Said ok for an object that does not exist.")


@check
def procedural_pattern_fits_the_object(lab):
    def scale():
        tree = bpy.data.objects["Cube"].active_material.node_tree
        return tree.nodes["Placement"].inputs["Scale"].default_value[0]
    lab.mcp.run("material.procedural", object_name="Cube", preset="wood")
    big = lab.blender(scale)
    lab.blender(lambda: [setattr(v, "co", v.co * 0.05) for v in bpy.data.objects["Cube"].data.vertices] and bpy.data.objects["Cube"].data.update())
    lab.mcp.run("material.procedural", object_name="Cube", preset="wood")
    small = lab.blender(scale)
    expect(abs(small / big - 20) < 0.5, f"The grain does not shrink with the object ({big:.2f}, then {small:.2f}), so a small product looks plain.")


@check
def camera_styles_move(lab):
    for style in ("turntable", "hero_reveal", "detail_orbit"):
        lab.mcp.run("product.camera", style=style, target_object="Cube", frames=24)
        path = lab.blender(lambda: track(bpy.context.scene.camera.name, (1, 8, 16, 24)))
        expect(len({tuple(p) for p in path}) == 4, f"'{style}' leaves the camera still at {path[0]}: key the move in handle_product_camera.")


@check
def turntable_loops_at_constant_speed(lab):
    lab.mcp.run("product.camera", style="turntable", target_object="Cube", frames=24, camera_distance=5)
    path = lab.blender(lambda: track(bpy.context.scene.camera.name, range(1, 25)))
    steps = [sum((a - b) ** 2 for a, b in zip(p, q)) ** 0.5 for p, q in zip(path, path[1:] + path[:1])]
    expect(min(steps) > 0.1 and max(steps) - min(steps) < 0.02, f"Turntable speed varies from {min(steps):.2f} to {max(steps):.2f} m a frame: "
                                           "set LINEAR on layered-action curves too, and end one step before 360 degrees.")


@check
def orbit_from_advanced_animation_is_linear(lab):
    lab.mcp.run("animation.advanced", action="turntable", target="Cube", frames=24)
    path = lab.blender(lambda: track("TurntableCam", (1, 2, 12, 13)))
    first, middle = (sum((a - b) ** 2 for a, b in zip(path[i], path[i + 1])) ** 0.5 for i in (0, 2))
    expect(abs(first - middle) < 0.05, f"The orbit eases ({first:.2f} m then {middle:.2f} m a frame): read curves with _get_action_fcurves.")


@check
def advanced_orbit_circles_its_target(lab):
    lab.blender(lambda: setattr(bpy.data.objects["Cube"], "location", (4, 3, 1)))
    lab.mcp.run("animation.advanced", action="turntable", target="Cube", frames=24, radius=5, height=3)
    path = lab.blender(lambda: track("TurntableCam", range(1, 26)))
    away = [math.dist(p[:2], (4, 3)) for p in path]
    expect(max(away) - min(away) < 0.01 and abs(away[0] - 5) < 0.01, f"The camera is {min(away):.1f} to {max(away):.1f} m from a cube at (4, 3): put the pivot on the target.")
    expect(path[0] != path[23] and path[0] == path[24], "The last frame repeats the first, so the loop stutters: key the full turn one frame after the end.")


@check
def bounce_falls_like_a_ball(lab):
    result = lab.mcp.run("animation.advanced", action="bounce", object_name="Cube", height=3, bounces=3)
    last = result["result"]["frames"]
    z = [p[2] for p in lab.blender(lambda: track("Cube", range(1, last + 1)))]
    pulls = [z[i - 1] - 2 * z[i] + z[i + 1] for i in range(1, len(z) - 1) if min(z[i - 1:i + 2]) > 0.001]  # change of speed, in the air
    expect(max(pulls) < 0 and max(pulls) / min(pulls) > 0.7, f"The pull on the ball goes from {min(pulls):.3f} to {max(pulls):.3f} m a frame; gravity is constant. Use Blender's QUAD easing, "
                                                             "and make lower bounces shorter.")


@check
def motion_spec_animates(lab):
    result = lab.mcp.run("workflow.motion_from_video", object_name="Cube", motion_spec={"keyframes": [
        {"frame": 1, "location": [0, 0, 0]}, {"frame": 24, "location": [5, 0, 3]}]})
    path = lab.blender(lambda: track("Cube", (1, 24)))
    expect(path == [[0, 0, 0], [5, 0, 3]], f"Said {result.get('status')} but the cube went {path}: compile rows to property/value in motion_spec.py.")


@check
def follow_path_moves(lab):
    lab.mcp.run("animation.advanced", action="follow_path", object_name="Cube", points=[[0, 0, 0], [5, 0, 0], [10, 0, 0]], frames=24)
    path = lab.blender(lambda: track("Cube", (1, 24)))
    expect(abs(path[1][0] - path[0][0] - 10) < 0.05, f"The object went {path}: turn on use_fixed_location, or offset_factor is ignored.")


@check
def world_color_wins_over_sky(lab):
    lab.mcp.run("scene.lighting_preset", preset="outdoor")
    lab.mcp.run("scene.world", color=[1, 0, 0])
    linked = lab.blender(lambda: bool(bpy.context.scene.world.node_tree.nodes["Background"].inputs["Color"].links))
    expect(not linked, "A sky texture still drives the world colour, so the new colour never shows: unlink it in handle_set_world.")


@check
def rotation_works_after_look_at(lab):
    lab.mcp.run("scene.camera", action="look_at", camera="Camera", target="Cube")
    lab.mcp.run("scene.modify_object", name="Camera", rotation=[90, 0, 0])
    angles = lab.blender(lambda: [round(v * 57.29578) for v in bpy.data.objects["Camera"].matrix_basis.to_euler()])
    expect(angles == [90, 0, 0], f"The camera stays at {angles}: look_at must leave it in euler mode.")


@check
def eevee_samples_apply(lab):
    lab.mcp.run("scene.render_settings", engine="eevee", samples=7)
    got = lab.blender(lambda: bpy.context.scene.eevee.taa_render_samples)
    expect(got == 7, f"EEVEE renders with {got} samples, not 7: set eevee.taa_render_samples.")


@check
def lighting_options_apply(lab):
    lab.mcp.run("product.lighting", preset="jewelry", gradient_bg=True, shadow_catcher=True)
    lights, catcher, gradient = lab.blender(lambda: (
        sum(o.name.startswith("OpenClaw") and o.type == "LIGHT" for o in bpy.data.objects),
        any(o.type == "MESH" and o.is_shadow_catcher for o in bpy.data.objects),
        any(n.type == "TEX_GRADIENT" for n in bpy.context.scene.world.node_tree.nodes)))
    expect(lights == 3 and catcher and gradient, f"jewelry gave lights={lights} shadow_catcher={catcher} gradient={gradient}: "
                                                 "send the rig from the server and use every option in handle_product_lighting.")


@check
def semantic_place_moves(lab):
    lab.mcp.run("scene.create_object", type="cube", name="Mug", size=0.5, location=[5, 5, 5])
    lab.mcp.run("scene.semantic_place", instruction="put the Mug on top of the Cube", object_name="Mug", target_name="Cube")
    spot = lab.blender(lambda: list(bpy.data.objects["Mug"].location))
    expect(abs(spot[0]) < 0.8 and abs(spot[2] - 1.25) < 0.1, f"The mug is at {spot}: parse the instruction before calling the bridge.")


@check
def one_object_recolors_alone(lab):
    def share():
        material = bpy.data.materials.new("Shared")
        material.use_nodes = True
        bpy.ops.mesh.primitive_cube_add(location=(4, 0, 0))
        bpy.context.object.name = "Other"
        for name in ("Cube", "Other"):
            bpy.data.objects[name].data.materials.clear()
            bpy.data.objects[name].data.materials.append(material)
    lab.blender(share)
    lab.mcp.run("scene.set_material", object_name="Cube", color=[1, 0, 0])
    lab.mcp.run("scene.set_material", object_name="Cube", roughness=0.1)
    cube, other = lab.blender(lambda: [[round(v, 1) for v in principled(n).inputs["Base Color"].default_value[:3]] for n in ("Cube", "Other")])
    expect(cube == [1, 0, 0], f"Changing only roughness reset the colour to {cube}: set only what was passed.")
    expect(other == [0.8, 0.8, 0.8], f"The other object turned {other} too: copy a shared material before editing it.")


# ── Mistakes that must be refused, with a way to fix them ───────────────────

@check
def misspelled_arguments_are_refused(lab):
    for key, arguments, hint in (
            ("scene.create_object", {"kind": "sphere", "name": "Typo"}, "type"),
            ("scene.modify_object", {"name": "Cube", "position": [5, 5, 5]}, "location"),
            ("animation.keyframe", {"object_name": "Cube", "frame": 3, "location": [1, 1, 1]}, "value"),
            ("model.modifier", {"object_name": "Cube", "modifier_type": "SUBSURF", "properties": {"level": 3}}, "levels")):
        result = lab.mcp.run(key, **arguments)
        expect(result.get("error") and hint in result["error"], f"{key} accepted {arguments} and said {result.get('status')}: refuse it and name '{hint}'.")


@check
def timeout_says_what_is_still_running(lab):
    def slow(samples):
        scene = bpy.context.scene
        scene.cycles.samples, scene.cycles.use_adaptive_sampling = samples, False
        scene.render.resolution_x, scene.render.resolution_y = 480, 270
    for samples in (500, 2000, 8000, 32000):  # a fast machine needs more work to still be rendering when the second caller gives up
        lab.blender(lambda: slow(samples))
        hasty = Session(lab.options.server_python, lab.options.repo, lab.options.port, {"OPENCLAW_TIMEOUT": "1.5"})
        try:
            result = hasty.run("scene.render", output_path=lab.path("slow.png"))
            second = hasty.run("scene.create_object", type="cube", name="Abandoned")  # queued behind the render, then given up on
        finally:
            hasty.close()
        created = lab.blender(lambda: "Abandoned" in bpy.data.objects)
        if second.get("status") != "ok":
            break
        lab.reset()
    expect(second.get("status") != "ok", "Blender finished every render before the second caller gave up, so this check proved nothing: raise the samples.")
    expect("still running" in str(result.get("error")), f"The timeout only says '{result.get('error')}': say what runs and not to resend.")
    expect(not created, "A command whose caller gave up ran anyway, so a retry does the work twice: drop it from the queue.")


# ── Files, versions, undo ───────────────────────────────────────────────────

@check
def glb_export_and_mesh_imports_work(lab):
    result = lab.mcp.run("io.export", filepath=lab.path("cube.glb"))
    checked = result.get("status") == "ok" or "npm install" in str(result.get("error"))  # the validator is a separate install
    expect(checked and os.path.exists(lab.path("cube.glb")), f"GLB export: {result.get('error')}. Put the repository on sys.path in the entrypoint.")
    lab.blender(lambda: (bpy.ops.wm.stl_export(filepath=lab.path("a.stl")), bpy.ops.wm.ply_export(filepath=lab.path("a.ply"))))
    for name in ("a.stl", "a.ply"):
        result = lab.mcp.run("io.import", filepath=lab.path(name))
        expect(result.get("status") == "ok", f"{name}: {result.get('error')}. Use wm.stl_import and wm.ply_import on Blender 4.1 and later.")


@check
def video_and_exr_output_work(lab):
    lab.blender(lambda: setattr(bpy.context.scene, "frame_end", 3))
    for name, extension in (("EXR", ".exr"), ("MP4", ".mp4")):
        lab.mcp.run("scene.render_settings", file_format=name)
        folder = lab.folder / name
        result = lab.mcp.run("scene.render", type="animation" if name == "MP4" else "image", output_path=str(folder / "out"))
        files = list(folder.glob(f"*{extension}")) if folder.exists() else []
        expect(files, f"{name} wrote nothing ({result.get('error')}): map the documented name to Blender's, and set media_type on Blender 5.")


@check
def good_sequence_runs(lab):
    result = lab.mcp.run("workflow.sequence", steps=[
        {"capability": "scene.modify_object", "arguments": {"name": "Cube", "location": [1, 2, 3]}, "observe_visual": False},
        {"capability": "scene.create_object", "arguments": {"type": "cone", "name": "Second"}, "observe_visual": False}])
    done = lab.blender(lambda: list(bpy.data.objects["Cube"].location) == [1, 2, 3] and "Second" in bpy.data.objects)
    expect(result.get("status") == "ok" and done, f"A two-step sequence did not finish: {result.get('error') or result.get('history')}.")


@check
def failed_sequence_restores_scene_and_file(lab):
    mine = lab.path("mine.blend")
    lab.blender(lambda: bpy.ops.wm.save_as_mainfile(filepath=mine))
    result = lab.mcp.run("workflow.sequence", steps=[
        {"capability": "scene.modify_object", "arguments": {"name": "Cube", "location": [9, 9, 9]}, "observe_visual": False},
        {"capability": "scene.modify_object", "arguments": {"name": "Missing"}, "observe_visual": False}])
    expect(result.get("failed_step") == 1 and (result.get("rollback") or {}).get("status") == "ok",
           f"The sequence never got to its second step, or could not roll back: {result.get('error') or result.get('rollback')}.")
    expect(lab.blender(lambda: list(bpy.data.objects["Cube"].location)) == [0, 0, 0], "The failed sequence left its first step in the scene.")
    lab.mcp.run("scene.modify_object", name="Cube", location=[2, 0, 0])
    before = os.path.getmtime(mine)
    time.sleep(0.05)
    lab.mcp.run("io.save", action="save")
    expect(os.path.getmtime(mine) > before, "After a rollback, saving goes to a temporary copy and the user's own file is not updated.")


# ── Eyes and measurement ────────────────────────────────────────────────────

@check
def views_differ_and_arrive_as_pictures(lab):
    lab.mcp.run("scene.create_object", type="cone", name="Cone", location=[3, 1, 0])
    result = lab.mcp.run("workflow.viewport_multiview", views=["front", "right", "top"])
    expect(len(set(lab.mcp.last_images)) == 3, f"Got {len(set(lab.mcp.last_images))} different pictures for 3 views ({result.get('error')}): "
                                               "aim a camera for each view and return MCP images.")
    expect(lab.mcp.last_chars < 20_000, f"The reply holds {lab.mcp.last_chars:,} characters of text: return pictures as images, not base64 text.")


@check
def a_perfect_copy_passes_and_a_wrong_one_does_not(lab):
    good, bad = lab.path("good.png"), lab.path("bad.png")
    lab.mcp.run("scene.render", output_path=good)
    lab.mcp.run("scene.modify_object", name="Cube", location=[2, 0, 0])
    lab.mcp.run("scene.render", output_path=bad)
    lab.mcp.run("workflow.reference_attach", path=good)
    lab.mcp.run("scene.modify_object", name="Cube", location=[0, 0, 0])
    same = lab.mcp.run("workflow.reference_score", preview=False)
    expect(same.get("verdict") is True, f"An identical render fails its own reference ({same.get('metrics')}): measure SSIM, do not leave it empty.")
    wrong = lab.mcp.run("workflow.reference_score", render_path=bad)
    expect(wrong.get("verdict") is False and wrong["metrics"]["furthest_regions"], "A wrong render passed, or the result does not say where it differs.")


@check
def a_product_in_the_wrong_colour_is_caught(lab):
    full = Session(lab.options.server_python, lab.options.repo, lab.options.port, env={"BLENDER_PRODUCT_SHOT_FAILURE_LOG": lab.path("failures.jsonl")},
                   entry="blender_mcp_server.py", wrap="params")
    try:
        brief = {"subject": "Cube", "quality": "fast", "resolution": "720p", "shadow_catcher": False, "min_psnr_db": 28}
        shots = {}
        for name, color in (("approved", [0.8, 0.1, 0.1]), ("same", [0.8, 0.1, 0.1]), ("wrong", [0.1, 0.355, 0.1])):
            golden = {} if name == "approved" else {"golden_image": lab.path("approved.png")}
            shots[name] = full.tool("blender_product_shot", **brief, material_preset="matte_plastic", color_override=color, output_path=lab.path(f"{name}.png"), **golden).get("data") or {}
    finally:
        full.close()
    expect(shots["same"].get("verdict") == "pass", f"The same shot twice does not match itself: {shots['same'].get('whats_off')}")
    expect(shots["wrong"].get("verdict") == "fail" and "PSNR" in str(shots["wrong"]["whats_off"]), f"A green product passes for a red one ({shots['wrong'].get('similarity')}): compare colour, not only brightness.")


@check
def a_still_video_does_not_pass_as_motion(lab):
    lab.blender(lambda: setattr(bpy.context.scene, "frame_end", 4))
    for frame, x in ((1, -2), (4, 2)):
        lab.mcp.run("animation.keyframe", object_name="Cube", frame=frame, property="location", value=[x, 0, 0])
    lab.mcp.run("scene.render", type="animation", output_path=lab.path("ref_"))
    reference = [lab.path(f"ref_{f:04d}.png") for f in range(1, 5)]
    moving = lab.mcp.run("workflow.reference_score_sequence", frames=reference, reference_frames=reference, allow_unsolved=True)
    frozen = lab.mcp.run("workflow.reference_score_sequence", frames=[reference[0]] * 4, reference_frames=reference, allow_unsolved=True)
    expect(moving.get("passed") is True, f"An identical animation fails: {moving.get('error') or moving.get('worst')}.")
    expect(frozen.get("passed") is False and frozen.get("motion_ratio") == 0, "A frozen animation is not caught: compare frame by frame.")


@check
def camera_of_a_video_is_copied(lab):
    """Film a scene with a known camera, hand over only the clip, and compare the camera that comes back with the one that filmed it."""
    clip, still, last = lab.path("clip.mp4"), lab.path("still.mp4"), 20

    truth = lab.blender(lambda: film_with_a_known_camera(clip, still, last))
    result = lab.mcp.run("workflow.reference_camera_solve", path=clip, camera_height=sum(p.z for p in truth) / last)
    expect(result.get("status") == "ok" and result["solved_frames"] == last, f"No camera from the clip: {result.get('error') or result}")
    expect(abs(result["lens_mm"] - 32) < 1, f"The clip was filmed at 32 mm; the answer is {result['lens_mm']} mm.")
    found = [Vector(p) for p in lab.blender(lambda: track("SolvedCamera", range(1, last + 1)))]
    stretch = (truth[-1] - truth[0]).length / (found[-1] - found[0]).length
    worst = max(abs((truth[a] - truth[b]).length - stretch * (found[a] - found[b]).length) for a in range(last) for b in range(a))
    expect(worst < 0.05 and 0.97 < stretch < 1.03, f"The copied path is up to {worst:.3f} m off over 3.7 m, and must be stretched {stretch:.2f} times.")
    expect(result["floor_found"] and abs(found[0].z - truth[0].z) < 0.05 and abs(found[-1].z - truth[-1].z) < 0.05,
           f"The floor is not at height 0: the camera went from {found[0].z:.2f} to {found[-1].z:.2f} m, not {truth[0].z:.2f} to {truth[-1].z:.2f}.")
    refused = lab.mcp.run("workflow.reference_camera_solve", path=still)
    expect("travels" in str(refused.get("error")), f"A clip from a camera that stands still must say why it cannot be solved, not {refused}.")


@check
def stale_addon_is_reported(lab):
    status = lab.mcp.tool("router_get_status").get("blender") or {}
    expect(status.get("connected") and status.get("addon_current") is True, "The server cannot tell which add-on version Blender runs: compare addon_sha from ping.")


def main() -> int:
    arguments = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else ([] if bpy.app.binary_path and "blender" in Path(sys.argv[0]).name.lower() else sys.argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--server-python", default=sys.executable, help="Python that has requirements.txt installed")
    parser.add_argument("--only", default="")
    parser.add_argument("--part", type=int, default=1, help="with --parts N, run every Nth check so N processes can share the work")
    parser.add_argument("--parts", type=int, default=1)
    options = parser.parse_args(arguments)
    options.repo = options.repo.resolve()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        options.port = probe.getsockname()[1]
    os.environ["OPENCLAW_PORT"] = str(options.port)
    sys.path.insert(0, str(options.repo / "blender_addon"))
    import openclaw_blender_bridge as bridge
    if not bridge.running:
        bridge.register()
    lab, results = Lab(options), []

    def work():
        for function in CHECKS[options.part - 1::options.parts] if options.parts > 1 else [c for c in CHECKS if options.only in c.__name__]:
            started = time.time()
            try:
                lab.mcp = Session(options.server_python, options.repo, options.port)
                lab.reset()
                function(lab)
                results.append((function.__name__, None))
            except Exception as exc:
                results.append((function.__name__, f"{'' if isinstance(exc, AssertionError) else type(exc).__name__ + ': '}{exc}"))
            finally:
                if lab.mcp:
                    lab.mcp.close()
            name, problem = results[-1]
            print(f"{'FAIL' if problem else 'ok  '} {name} ({time.time() - started:.1f}s){': ' + problem if problem else ''}", flush=True)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    while worker.is_alive():  # Blender's timers do not run in background mode, so turn the same callback by hand
        bridge.timer_callback()
        while not lab.jobs.empty():
            lab.jobs.get()()
        time.sleep(0.005)
    bridge.running = False
    shutil.rmtree(lab.folder, ignore_errors=True)
    failed = sum(problem is not None for _, problem in results)
    print(f"{len(results) - failed} of {len(results)} checks pass on Blender {bpy.app.version_string}")
    return int(bool(failed) or not results)


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # Blender's own Python would otherwise keep running
