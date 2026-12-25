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

CHECKS = []


def check(function):
    CHECKS.append(function)
    return function


class Session:
    """One guided MCP server process, spoken to in plain JSON-RPC."""

    def __init__(self, python: str, repo: Path, port: int, env: dict | None = None):
        self.process = subprocess.Popen(
            [python, str(repo / "server" / "blender_mcp_guided.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=repo, env={**os.environ, "OPENCLAW_PORT": str(port), "BLENDER_PORT": str(port), **(env or {})})
        self.count, self.last_chars, self.last_images = 0, 0, []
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
        content = self._send("tools/call", {"name": name, "arguments": {"input": arguments}})["content"]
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
def an_import_keeps_its_textures_and_moves_as_one(lab):
    model = str(lab.options.repo / "models" / "sedan.glb")
    result = lab.mcp.run("io.import", filepath=model, name="Car", location=[2, 1, 0], rotation=[0, 0, 90], longest_side=4)
    pink, low, high = lab.blender(lambda: (
        [i.name for i in bpy.data.images if i.source == "FILE" and not i.packed_file and not os.path.isfile(bpy.path.abspath(i.filepath))],
        *[[f((o.matrix_world @ __import__("mathutils").Vector(c))[k] for o in bpy.data.objects["Car"].children_recursive if o.type == "MESH" for c in o.bound_box) for k in range(3)] for f in (min, max)]))
    expect(not pink and not (result["result"] or {}).get("missing_textures"), f"The car shows pink, {pink} not found: its textures are in a folder further down.")
    expect(abs(high[0] - low[0] - 4) < 0.05 and abs(low[2]) < 0.05 and abs((low[1] + high[1]) / 2 - 1) < 0.1, f"The car reaches from {low} to {high}, not 4 m long on the ground at [2, 1].")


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
def stale_addon_is_reported(lab):
    status = lab.mcp.tool("router_get_status").get("blender") or {}
    expect(status.get("connected") and status.get("addon_current") is True, "The server cannot tell which add-on version Blender runs: compare addon_sha from ping.")


@check
def a_render_comes_back_as_its_own_picture(lab):
    result = lab.mcp.run("scene.render", output_path=lab.path("own_look.png"))
    seen = (result.get("visual_observation") or {}).get("filepath")
    expect(seen == lab.path("own_look.png"), f"After a render the caller is shown {seen}: show the render, or what went wrong in it stays hidden.")


@check
def a_procedural_material_takes_plain_colours_and_shows(lab):
    result = lab.mcp.run("material.procedural", object_name="Cube", preset="wood", name="Maple", color1=[0.55, 0.3, 0.12], color2=[0.4, 0.2, 0.08], roughness=0.4)
    names, rough = lab.blender(lambda: ([m.name for m in bpy.data.objects["Cube"].data.materials], [n.inputs["Roughness"].default_value for n in bpy.data.materials["Maple"].node_tree.nodes if n.type == "BSDF_PRINCIPLED"][0]
                                        if "Maple" in bpy.data.materials else None))
    expect(names == ["Maple"] and abs((rough or 0) - 0.4) < 1e-4, f"The cube holds {names}, roughness {rough} ({result.get('error')}): replace the old material, since no face shows an extra one.")
    refused = lab.mcp.run("material.procedural", object_name="Nobody", preset="wood", name="Stray")
    expect(refused.get("status") == "failed" and not lab.blender(lambda: "Stray" in bpy.data.materials), "A material for an object that is not there must be refused before it is made.")


# ── Matching a picture by measuring ─────────────────────────────────────────

def hidden_scene():
    """A cube on a floor with settings the MCP is not told."""
    scene, cube, lamp = bpy.context.scene, bpy.data.objects["Cube"], bpy.data.objects["Light"]
    bpy.ops.mesh.primitive_plane_add(size=30, location=(0, 0, -1))
    bpy.context.object.name = "Floor"
    for name, color in (("Cube", (0.7, 0.08, 0.05, 1)), ("Floor", (0.25, 0.3, 0.4, 1))):
        material = bpy.data.materials.new(name)
        material.use_nodes = True
        bpy.data.objects[name].data.materials.clear()
        bpy.data.objects[name].data.materials.append(material)
        principled(name).inputs["Base Color"].default_value = color
    cube.location, cube.rotation_euler.z, lamp.data.energy = (0.5, -0.4, 0), 0.5, 1500
    scene.view_settings.view_transform = "Standard"
    scene.cycles.samples, scene.render.resolution_x, scene.render.resolution_y = 32, 160, 90
    scene.camera.data.lens = 45


def rough_guess():
    cube, lamp = bpy.data.objects["Cube"], bpy.data.objects["Light"]
    cube.location, cube.rotation_euler.z, lamp.data.energy = (0, 0, 0), 0.1, 700
    principled("Cube").inputs["Base Color"].default_value = (0.5, 0.3, 0.2, 1)
    principled("Floor").inputs["Base Color"].default_value = (0.4, 0.4, 0.4, 1)
    bpy.context.scene.view_settings.view_transform = "AgX"


@check
def one_light_changes_alone(lab):
    lab.mcp.run("scene.light", action="create", name="Rim", type="area", energy=50, location=[3, 0, 2], target="Cube", size=2)
    lab.mcp.run("scene.light", name="Light", energy=123, color=[1, 0.5, 0.2])
    rim, key, aim = lab.blender(lambda: (bpy.data.objects["Rim"].data.energy, bpy.data.objects["Light"].data.energy,
                                         (bpy.data.objects["Rim"].matrix_world.to_quaternion() @ __import__("mathutils").Vector((0, 0, -1)))[:]))
    expect((rim, key) == (50, 123), f"Lights hold {rim} and {key} W, not 50 and 123: set only the named light in handle_light.")
    expect(aim[0] < -0.7, f"The new light points {aim}, not at the cube: aim after moving.")
    refused = lab.mcp.run("scene.light", action="create", name="Sun", type="sun", size=2)
    expect("angle" in str(refused.get("error")) and not lab.blender(lambda: "Sun" in bpy.data.objects), "A sun has no size: refuse before creating anything, and name 'angle'.")


@check
def color_management_applies_or_refuses(lab):
    lab.mcp.run("scene.color_management", view_transform="AgX", look="Punchy", exposure=1.5)
    got = lab.blender(lambda: (bpy.context.scene.view_settings.view_transform, bpy.context.scene.view_settings.look, bpy.context.scene.view_settings.exposure))
    expect(got[0] == "AgX" and "Punchy" in got[1] and got[2] == 1.5, f"Colour management is {got}: set the look by its short name too.")
    refused = lab.mcp.run("scene.color_management", view_transform="Agx2")
    after = lab.blender(lambda: (bpy.context.scene.view_settings.view_transform, bpy.context.scene.view_settings.look, bpy.context.scene.view_settings.exposure))
    expect("Standard" in str(refused.get("error")) and after == got, f"A wrong name must change nothing and list the right ones: {refused.get('error')}, now {after}.")


@check
def an_empty_scene_can_be_set_up(lab):
    lab.mcp.run("scene.delete_object", names=[o["name"] for o in lab.mcp.run("scene.info")["result"]["objects"]])
    for key, args in (("scene.render_settings", {"engine": "cycles", "samples": 16}), ("scene.world", {"color": [0, 0, 0], "strength": 0})):
        result = lab.mcp.run(key, **args)
        expect(result.get("status") == "ok", f"{key} in an empty scene says '{result.get('error')}': the setting was made, so there is nothing to report as failed.")


@check
def a_fit_finds_hidden_numbers_and_undoes(lab):
    path = lab.path("hidden.png")
    lab.blender(hidden_scene)
    lab.mcp.run("scene.render", output_path=path)
    lab.blender(rough_guess)

    def state():
        cube = bpy.data.objects["Cube"]
        return [round(v, 4) for v in (*cube.location, *cube.scale, bpy.data.objects["Light"].data.energy, *bpy.context.scene.camera.location,
                                      *principled("Cube").inputs["Base Color"].default_value[:3], bpy.context.scene.cycles.samples, bpy.context.scene.render.resolution_x)]
    start = lab.blender(state)
    lab.mcp.run("workflow.reference_attach", path=path)
    result = lab.mcp.run("workflow.reference_fit", max_seconds=20)
    before, after = (result.get("before") or {}).get("psnr", 0), (result.get("after") or {}).get("psnr", 0)
    expect(after > 27 and after > before + 6, f"The fit went from {before} to {after} dB ({result.get('error')}). Run scripts/fit_bench.py to see whether every scene got worse.")
    expect(len(lab.mcp.last_images) == 1, "The fit returned no side-by-side picture.")
    if not result.get("finished"):
        again = lab.mcp.run("workflow.reference_fit", resume=True, max_seconds=10)
        expect((again.get("after") or {}).get("psnr", 0) > after - 0.5, f"Carrying on made it worse: {after} to {again.get('after')} ({again.get('error')}).")
    fitted = lab.blender(state)
    expect(fitted[-2:] == start[-2:], f"The fit left its own samples or resolution behind: {fitted[-2:]}.")
    lab.mcp.run("workflow.reference_fit", undo=True)
    expect(lab.blender(state) == start, "Undo does not put back what the fit changed: keep every channel in _before.")


@check
def matching_pieces_stay_matching(lab):
    def pieces():
        """A board with three equal balls on black: nothing but the camera says where it stands."""
        scene, cube = bpy.context.scene, bpy.data.objects["Cube"]
        cube.scale = (1.5, 1.5, 0.3)
        for i, spot in enumerate(((-0.8, 0.5), (0.7, 0.8), (0.3, -0.7))):
            bpy.ops.mesh.primitive_uv_sphere_add(radius=0.3, location=(*spot, 0.6))
            bpy.context.object.name = f"Ball{i}"
        scene.cycles.samples, scene.render.resolution_x, scene.render.resolution_y = 16, 160, 90
        scene.world.color = (0, 0, 0)
    lab.blender(pieces)
    lab.mcp.run("scene.render", output_path=lab.path("pieces.png"))

    def guess():
        for i in range(3):
            ball = bpy.data.objects[f"Ball{i}"]
            ball.scale, ball.location.x = (0.8,) * 3, ball.location.x + 0.08 * (i - 1)
    lab.blender(guess)
    result = lab.mcp.run("workflow.reference_fit", reference=lab.path("pieces.png"), what=["camera", "objects"], max_seconds=12)
    sizes, board = lab.blender(lambda: ([[round(v, 4) for v in bpy.data.objects[f"Ball{i}"].scale] for i in range(3)], bpy.data.objects["Cube"].location[:]))
    expect(sizes[0] == sizes[1] == sizes[2] and sizes[0][0] > 0.85, f"Three equal balls now measure {sizes} ({result.get('error')}): fit one size for pieces of one kind.")
    expect(max(abs(v) for v in board[:2]) < 1e-4, f"The board moved to {board}. With no floor in view, that is the camera's to explain.")


@check
def a_fit_keeps_a_good_layout_when_something_is_missing(lab):
    def street():
        """Nine blocks, and a dark wall with a caption that only the reference has."""
        hidden_scene()
        for i in range(8):
            bpy.ops.mesh.primitive_cube_add(size=0.7, location=(-3 + i * 0.9, 1.5 + (i % 3), -0.65), rotation=(0, 0, i))
            bpy.context.object.name = f"Block{i}"
            bpy.context.object.data.materials.append(bpy.data.materials["Cube"])
        bpy.ops.mesh.primitive_cube_add(size=1, location=(-2, 9, 1), scale=(9, 0.2, 5))
        bpy.context.object.name = "Wall"

    def caption(path):
        picture = bpy.data.images.load(path)
        width, height = picture.size
        pixels = list(picture.pixels)
        pixels[:width * (height // 8) * 4] = [1.0] * (width * (height // 8) * 4)
        picture.pixels = pixels
        picture.save()

    def places():
        return {o.name: o.matrix_world.translation[:] for o in bpy.data.objects if o.type == "MESH"}
    lab.blender(street)
    lab.mcp.run("scene.render", output_path=lab.path("street.png"))
    lab.blender(lambda: (caption(lab.path("street.png")), bpy.data.objects.remove(bpy.data.objects["Wall"])))
    before = lab.blender(places)
    result = lab.mcp.run("workflow.reference_fit", reference=lab.path("street.png"), what=["camera", "objects"], ignore=[[0, 0.87, 1, 1]], max_seconds=20)
    after = lab.blender(places)
    lost = {n: round(sum((a - b) ** 2 for a, b in zip(after[n], before[n])) ** 0.5, 2) for n in before if n != "Floor"}
    expect(result.get("status") == "ok" and max(lost.values()) < 0.25, f"Everything stood right, yet the fit moved things by {lost} ({result.get('error')}) to make up for a wall and a caption the scene lacks.")


@check
def a_fit_refuses_what_it_cannot_do(lab):
    missing = lab.mcp.run("workflow.reference_fit", reference="/nowhere.png")
    lab.mcp.run("scene.render", output_path=lab.path("own.png"))
    unknown = lab.mcp.run("workflow.reference_fit", reference=lab.path("own.png"), keep=["Nobody"])
    motion = lab.mcp.run("workflow.reference_fit_motion", frames=[lab.path("own.png")] * 2, animate=["Nobody"])
    for result, word in ((missing, "not found"), (unknown, "Nobody"), (motion, "Nobody")):
        expect(result.get("status") == "failed" and word in str(result.get("error")), f"Expected a refusal that says '{word}', got {result.get('error')}.")


@check
def a_motion_fit_refuses_another_scene(lab):
    lab.blender(hidden_scene)
    lab.mcp.run("scene.render", output_path=lab.path("start.png"))
    lab.blender(lambda: (setattr(bpy.data.objects["Light"].data, "energy", 1), setattr(bpy.context.scene.world, "color", (0, 0, 0)), bpy.context.scene.world.node_tree.nodes["Background"].inputs[1].__setattr__("default_value", 0)))
    spot = lab.blender(lambda: bpy.data.objects["Cube"].location[:])
    result = lab.mcp.run("workflow.reference_fit_motion", frames=[lab.path("start.png")] * 2, animate=["Cube"], max_seconds=5)
    expect("first reference frame" in str(result.get("error")) and lab.blender(lambda: bpy.data.objects["Cube"].location[:]) == spot,
           f"The first frame looks nothing like the scene, yet the answer is '{result.get('error')}': say so before searching.")


def follow_to_the_end(lab, tries=4, **args):
    """A busy computer may need more than one slice of time, so carry on as a caller would."""
    result = lab.mcp.run("workflow.reference_fit_motion", max_seconds=40, **args)
    while tries and not result.get("finished") and not result.get("error"):
        before, tries = result["matched_frames"], tries - 1
        result = lab.mcp.run("workflow.reference_fit_motion", resume=True, max_seconds=40)
        expect(result.get("matched_frames", 0) >= before, f"Carrying on lost frames: {before} matched, then {result.get('matched_frames')} ({result.get('error')}).")
    return result


@check
def a_motion_fit_follows_and_undoes(lab):
    lab.blender(hidden_scene)

    def rest():
        bpy.context.scene.frame_end = 6
        bpy.ops.mesh.primitive_uv_sphere_add(radius=0.4, location=(-2.6, 2.5, -0.6))
        bpy.context.object.name = "Resting"
    lab.blender(rest)
    path = [[-1.5, 0, 0], [-0.9, 0, 0.7], [-0.3, 0, 1.0], [0.3, 0.1, 1.0], [0.9, 0.2, 0.7], [1.5, 0.3, 0]]
    for frame, spot in enumerate(path, 1):
        lab.mcp.run("animation.keyframe", object_name="Cube", frame=frame, property="location", value=spot)
    lab.mcp.run("scene.render", type="animation", output_path=lab.path("hop_"))
    lab.mcp.run("animation.clear", object_name="Cube")
    lab.blender(lambda: setattr(bpy.data.objects["Cube"], "location", path[0]))
    result = follow_to_the_end(lab, frames=[lab.path(f"hop_{f:04d}.png") for f in range(1, 7)], animate=["Cube", "Resting"])
    got = lab.blender(lambda: track("Cube", range(1, 7)))
    miss = max(sum((a - b) ** 2 for a, b in zip(p, q)) ** 0.5 for p, q in zip(got, path))
    expect(miss < 0.25, f"The cube is up to {miss:.2f} m from the reference path ({result.get('error')}): {got}.")
    expect((result.get("movement_followed") or {}).get("mean", 0) > 0.9, f"The cube follows, but movement_followed says {result.get('movement_followed')}.")
    rested = lab.blender(lambda: track("Resting", range(1, 7)))
    expect(all(spot == rested[0] for spot in rested), f"The ball at rest wanders: {rested}. Search only what the reference changes.")
    lab.mcp.run("workflow.reference_fit_motion", undo=True)
    still = lab.blender(lambda: track("Cube", (1, 3, 6)))
    expect(still == [path[0]] * 3, f"After undo the cube still moves or sits elsewhere: {still}.")


@check
def a_rig_moves_with_the_fit_and_its_bones_follow(lab):
    def rig():
        """Two blocks on two bones. A character is the same thing with more of them."""
        hidden_scene()
        bpy.data.objects.remove(bpy.data.objects["Cube"])
        data = bpy.data.armatures.new("Rig")
        holder = bpy.data.objects.new("Rig", data)
        bpy.context.collection.objects.link(holder)
        bpy.context.view_layer.objects.active = holder
        bpy.ops.object.mode_set(mode="EDIT")
        for i in range(2):
            bone = data.edit_bones.new(f"Bone{i}")
            bone.head, bone.tail, bone.parent = (0, 0, -1 + 1.4 * i), (0, 0, 0.4 + 1.4 * i), data.edit_bones.get("Bone0") if i else None
        bpy.ops.object.mode_set(mode="OBJECT")
        for i, color in enumerate(((0.8, 0.2, 0.05, 1), (0.05, 0.3, 0.8, 1))):
            bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, -0.3 + 1.4 * i))
            block = bpy.context.object
            block.name, block.scale = f"Part{i}", (0.6, 0.4, 1.3)
            made = bpy.data.materials.new(block.name)
            made.use_nodes = True
            block.data.materials.append(made)
            principled(block.name).inputs["Base Color"].default_value = color
            bpy.context.view_layer.update()
            place = block.matrix_world.copy()
            block.parent, block.parent_type, block.parent_bone = holder, "BONE", f"Bone{i}"
            bpy.context.view_layer.update()
            block.matrix_world = place
        for bone in holder.pose.bones:
            bone.rotation_mode = "XYZ"

    def tip():
        return [round(v, 3) for v in bpy.data.objects["Part1"].matrix_world.translation]
    lab.blender(rig)
    truth, files = [], []
    for i, (low, high) in enumerate(((0, 0), (0.25, 0.3), (0.5, 0.6))):
        def bend():
            for name, angle in (("Bone0", low), ("Bone1", high)):
                bpy.data.objects["Rig"].pose.bones[name].rotation_euler.z = angle
            bpy.context.view_layer.update()
        lab.blender(bend)
        files.append(lab.path(f"bend_{i}.png"))
        lab.mcp.run("scene.render", output_path=files[-1])
        truth.append(lab.blender(tip))

    def shift():
        for bone in bpy.data.objects["Rig"].pose.bones:
            bone.rotation_euler = (0, 0, 0)
        bpy.data.objects["Rig"].location.x += 0.3
    lab.blender(shift)
    lab.mcp.run("workflow.reference_fit", reference=files[0], what=["objects"], max_seconds=15)
    back = lab.blender(lambda: bpy.data.objects["Rig"].location.x)
    expect(abs(back) < 0.06, f"The rig stands {back:.2f} m from where the picture has it: fit what a shape hangs on, not only free shapes.")
    result = follow_to_the_end(lab, frames=files, animate=["Rig:Bone0", "Rig:Bone1"])
    lab.blender(lambda: bpy.context.scene.frame_set(3))
    end = lab.blender(tip)
    miss = sum((a - b) ** 2 for a, b in zip(end, truth[-1])) ** 0.5
    expect(miss < 0.25, f"The upper part ends {miss:.2f} m from the reference ({result.get('error')}, followed {result.get('movement_followed')}).")


@check
def video_frames_come_out_in_order(lab):
    lab.blender(lambda: setattr(bpy.context.scene, "frame_end", 5))
    for frame, x in ((1, -3), (5, 3)):
        lab.mcp.run("animation.keyframe", object_name="Cube", frame=frame, property="location", value=[x, 0, 0])
    lab.mcp.run("scene.render_settings", resolution_x=1280, resolution_y=720, samples=1)
    lab.mcp.run("scene.render", type="animation", output_path=lab.path("clip.mp4"))
    made = sorted(p.name for p in lab.folder.glob("clip*"))
    expect(made == ["clip.mp4"], f"An animation to clip.mp4 wrote {made[:3]}: the name asks for one video.")
    lab.blender(lambda: bpy.context.scene.frame_set(1))
    lab.mcp.run("scene.render", output_path=lab.path("whole.png"))
    result = lab.mcp.run("workflow.reference_frames", video=lab.path("clip.mp4"))
    frames = result.get("frames") or []
    expect(len(frames) == 5 and len({Path(f).read_bytes() for f in frames}) == 5, f"5 moving frames came out as {len(frames)} files, {len({Path(f).read_bytes() for f in frames})} different ({result.get('error')}).")
    lab.mcp.run("workflow.reference_attach", path=lab.path("whole.png"))
    score = lab.mcp.run("workflow.reference_score", render_path=frames[0])
    psnr = (score.get("metrics") or score).get("psnr", 0)
    expect(psnr > 25, f"A frame of a large video is {psnr} dB from the same frame rendered as a picture: shrink the video to the frame, do not cut it off.")
    result = lab.mcp.run("workflow.reference_frames", video=lab.path("clip.mp4"))
    expect(lab.blender(lambda: len(bpy.data.scenes)) == 1 and len(lab.mcp.last_images) == 1, "Cutting a video left its helper scene behind, or showed no strip.")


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
