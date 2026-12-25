#!/usr/bin/env python3
"""How closely does workflow.reference_fit copy a picture? Run this before and after changing the search.

It renders references with random settings, spoils every number the way a rough block-in does, and lets the MCP fit them
back, in a real Blender through the real server. Compare whole runs: one scene alone says little.

    python scripts/fit_bench.py                         # with Blender's own `bpy` package installed
    blender -b --factory-startup --python scripts/fit_bench.py -- --server-python .venv/bin/python
    ... --scenes shapes product --seeds 1 2 --seconds 120 --out /tmp/fit
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import os
from pathlib import Path
import random
import sys
import threading
import time

import bpy
from mathutils import Euler, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_checks import Lab, Session  # noqa: E402


def material(name, color, rough=0.5, metal=0.0):
    made = bpy.data.materials.new(name)
    made.use_nodes = True
    shader = next(n for n in made.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    shader.inputs["Base Color"].default_value = (*color, 1)
    shader.inputs["Roughness"].default_value, shader.inputs["Metallic"].default_value = rough, metal
    return made


def solid(kind, name, look, location, turn=0.0, scale=(1, 1, 1), smooth=False, tilt=0.0, **options):
    getattr(bpy.ops.mesh, f"primitive_{kind}_add")(location=location, rotation=(tilt, 0, turn), **options)
    obj = bpy.context.object
    obj.name, obj.scale = name, scale
    obj.data.materials.append(look)
    if smooth:
        bpy.ops.object.shade_smooth()


def aimed(data, name, location, at):
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    obj.location = location
    obj.rotation_euler = (Vector(at) - Vector(location)).to_track_quat("-Z", "Y").to_euler()
    return obj


def lamp(kind, name, energy, location, at=(0, 0, 0), color=(1, 1, 1), **settings):
    data = bpy.data.lights.new(name, kind)
    data.energy, data.color = energy, color
    for key, value in settings.items():
        setattr(data, key, value)
    aimed(data, name, location, at)


def build(kind, seed):
    r = random.Random(f"{kind}-{seed}")
    u, paint = r.uniform, lambda low=0.03, high=0.85: [r.uniform(low, high) for _ in range(3)]
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine, scene.cycles.samples = "CYCLES", 64
    scene.render.resolution_x, scene.render.resolution_y = 480, 270
    camera = bpy.data.cameras.new("Camera")

    def look(location, at, lens, sky, strength):
        camera.lens = lens
        scene.camera = aimed(camera, "Camera", location, at)
        scene.world = bpy.data.worlds.new("World")
        scene.world.use_nodes = True
        shade = scene.world.node_tree.nodes["Background"]
        shade.inputs[0].default_value, shade.inputs[1].default_value = (*sky, 1), strength
    transform, contrast = r.choice(["Standard", "AgX", "Filmic"]), "None"
    if kind == "shapes":
        solid("plane", "Floor", material("Floor", [u(0.3, 0.7)] * 3, 0.8), (0, 0, 0), size=30)
        solid("cube", "Box", material("Box", paint()), (u(-2.4, -1.4), u(-0.5, 0.5), 0.6), u(0, 1.5), (0.6, 0.6, 0.6))
        solid("uv_sphere", "Ball", material("Ball", paint(), 0.3), (u(-0.4, 0.4), u(-1, 0.3), 0.8), 0, (0.8, 0.8, 0.8), True)
        solid("cone", "Cone", material("Cone", paint()), (u(1.5, 2.4), u(-0.5, 0.8), 0.75), 0, (0.7, 0.7, 0.75))
        lamp("SUN", "Sun", u(2, 5), (0, 0, 5), (u(-4, 4), u(-3, 4), 0), angle=0.05)
        look((u(-3, 3), -7.5, u(2, 4)), (0, 0, 0.6), u(38, 55), [0.6, 0.7, 0.9], u(0.3, 0.8))
    elif kind == "product":
        solid("plane", "Backdrop", material("Backdrop", paint(0.3, 0.9), 0.7), (0, 0, 0), size=30)
        solid("cylinder", "Bottle", material("Bottle", paint(), 0.15), (0, 0, 0.9), 0, (0.45, 0.45, 0.9), True, vertices=64)
        solid("cylinder", "Cap", material("Cap", paint(0.5, 0.9), 0.25, 1), (0, 0, 2.0), 0, (0.25, 0.25, 0.2), True, vertices=64)
        solid("cube", "Carton", material("Carton", paint()), (u(1, 1.4), u(0.1, 0.5), 0.7), u(0.2, 1), (0.4, 0.3, 0.7))
        lamp("AREA", "Key", u(200, 500), (-3, -2.5, 4), (0, 0, 1), size=u(1, 3))
        lamp("AREA", "Fill", u(40, 150), (4, -2, 2), (0, 0, 1), (1, 0.8, 0.6), size=2)
        look((u(-1, 1), -6, 1.8), (0.4, 0, 0.9), u(50, 75), [1, 1, 1], u(0.05, 0.3))
        transform, contrast = "AgX", r.choice(["None", "AgX - Medium High Contrast"])
    elif kind == "room":
        for name, spot, tilt in (("Floor", (0, 0, 0), 0), ("Back", (0, 3, 2), math.pi / 2)):
            solid("plane", name, material(name, paint(0.3, 0.8), 0.8), spot, tilt=tilt, size=8)
        wood = material("Table", paint(0.1, 0.5), 0.4)
        solid("cube", "Table", wood, (0, 0.8, 0.75), 0, (1.1, 0.6, 0.06))
        for i, (x, y) in enumerate(((-1, 0.4), (1, 0.4), (-1, 1.2), (1, 1.2))):
            solid("cylinder", f"Leg{i}", wood, (x, y, 0.36), 0, (0.05, 0.05, 0.36))
        solid("uv_sphere", "Vase", material("Vase", paint(), 0.2), (u(-0.6, 0.6), 0.8, 1.05), 0, (0.22, 0.22, 0.28), True)
        solid("cube", "Book", material("Book", paint(), 0.7), (u(-0.8, -0.4), 0.7, 0.86), u(0, 1), (0.2, 0.15, 0.05))
        lamp("POINT", "Lamp", u(150, 400), (u(-1, 2), -1, 3.2), color=(1, 0.8, 0.6), shadow_soft_size=0.2)
        look((u(0.5, 2), -5, 2.2), (-0.3, 0.8, 0.9), u(35, 50), [0.5, 0.6, 0.8], u(0.1, 0.4))
    else:  # crowd
        solid("plane", "Floor", material("Floor", paint(0.2, 0.7), 0.6), (0, 0, 0), size=40)
        for i in range(8):
            half = u(0.25, 0.6)
            solid(r.choice(["cube", "uv_sphere", "cylinder", "cone"]), f"Thing{i}", material(f"Thing{i}", paint(), u(0.1, 0.8), r.choice([0, 0, 1])),
                  ((i % 4 - 1.5) * 1.5 + u(-0.3, 0.3), (i // 4) * 1.7 - 0.6 + u(-0.3, 0.3), half), u(0, 3), (half, half * u(0.7, 1.3), half))
        lamp("SUN", "Sun", u(2, 5), (0, 0, 5), (u(-4, 4), u(-3, 4), 0), color=(1, 0.9, 0.75), angle=0.02)
        look((u(-2, 2), -8, u(3, 5)), (0, 0, 0.4), u(38, 50), [0.4, 0.6, 1], u(0.3, 0.9))
    scene.view_settings.view_transform, scene.view_settings.look = transform, contrast
    bpy.context.view_layer.update()


def spoil(seed):
    """What a rough block-in by eye gets wrong."""
    r = random.Random(f"spoil-{seed}")
    scene, off = bpy.context.scene, lambda amount: r.gauss(0, amount)
    camera = scene.camera
    at = camera.location + camera.matrix_world.to_quaternion() @ Vector((0, 0, -7))
    away = camera.location - at
    away.rotate(Euler((0, 0, off(0.15))))
    camera.location = at + away * math.exp(off(0.1)) + Vector((0, 0, off(0.4)))
    at += Vector((off(0.25), off(0.25), off(0.15)))
    camera.rotation_euler = (at - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera.data.lens *= math.exp(off(0.12))
    for obj in scene.objects:
        if obj.type == "MESH" and min(obj.dimensions) > 1e-3 and not obj.name.startswith("Leg"):
            size = max(obj.dimensions)
            obj.location += Vector((off(0.2) * size, off(0.2) * size, off(0.05) * size))
            obj.rotation_euler.z += off(0.3)
            grow = math.exp(off(0.12))
            obj.scale = [v * grow * math.exp(off(0.06)) for v in obj.scale]
        elif obj.type == "LIGHT":
            obj.data.energy *= math.exp(off(0.7))
            obj.data.color = (1, 1, 1)
            if obj.data.type == "SUN":
                obj.rotation_euler = (r.uniform(0.3, 1), 0, r.uniform(0, 6.28))
            else:
                obj.location += Vector((off(1), off(1), off(0.5)))
                obj.rotation_euler = (-obj.location).to_track_quat("-Z", "Y").to_euler()
    for made in bpy.data.materials:
        for shader in (n for n in made.node_tree.nodes if n.type == "BSDF_PRINCIPLED"):
            base = shader.inputs["Base Color"]
            base.default_value = [min(1, max(0, v ** 0.45 + off(0.1))) ** 2.2 for v in base.default_value[:3]] + [1]
            shader.inputs["Roughness"].default_value = 0.5
    shade = scene.world.node_tree.nodes["Background"]
    shade.inputs[0].default_value, shade.inputs[1].default_value = (0.5, 0.5, 0.5, 1), 0.5
    scene.view_settings.look = "None"
    scene.view_settings.view_transform = "AgX"
    bpy.context.view_layer.update()


def main() -> int:
    arguments = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenes", nargs="+", default=["shapes", "product", "room", "crowd"], choices=["shapes", "product", "room", "crowd"])
    parser.add_argument("--seeds", nargs="+", type=int, default=[1])
    parser.add_argument("--seconds", type=float, default=120, help="search time for each scene")
    parser.add_argument("--engine", choices=["cycles", "eevee"], default="cycles", help="eevee needs a GPU")
    parser.add_argument("--out", type=Path, default=Path("/tmp/blender-mcp-fit-bench"))
    parser.add_argument("--server-python", default=sys.executable)
    options = parser.parse_args(arguments)
    options.out.mkdir(parents=True, exist_ok=True)
    options.repo, options.port = Path(__file__).resolve().parents[1], 9900 + os.getpid() % 1000
    os.environ["OPENCLAW_PORT"] = str(options.port)
    sys.path.insert(0, str(options.repo / "blender_addon"))
    import openclaw_blender_bridge as bridge
    if not bridge.running:
        bridge.register()
    lab, rows = Lab(options), []

    def work():
        for kind in options.scenes:
            for seed in options.seeds:
                mcp = Session(options.server_python, options.repo, options.port)
                reference = str(options.out / f"{kind}_{seed}_reference.png")
                lab.blender(lambda: build(kind, seed))
                mcp.run("scene.render_settings", engine=options.engine, samples=64)
                mcp.run("scene.render", output_path=reference)
                lab.blender(lambda: spoil(seed))
                result = mcp.run("workflow.reference_fit", reference=reference, max_seconds=options.seconds)
                if mcp.last_images:
                    (options.out / f"{kind}_{seed}.jpg").write_bytes(base64.b64decode(mcp.last_images[0]))
                row = {"scene": kind, "seed": seed, "before": (result.get("before") or {}).get("psnr"), "after": (result.get("after") or {}).get("psnr"),
                       "ssim": (result.get("after") or {}).get("ssim"), "finished": result.get("finished"), "renders": result.get("renders"), "error": result.get("error")}
                rows.append(row)
                print("BENCH", json.dumps(row), flush=True)
                mcp.close()

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    while worker.is_alive():
        bridge.timer_callback()
        while not lab.jobs.empty():
            lab.jobs.get()()
        time.sleep(0.005)
    (options.out / "scores.json").write_text(json.dumps(rows, indent=1))
    scores = [row["after"] for row in rows if row["after"]]
    print(f"BENCH mean {sum(scores) / max(len(scores), 1):.1f} dB over {len(scores)} scenes, pictures in {options.out}")
    return int(len(scores) < len(rows) or not rows)


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
