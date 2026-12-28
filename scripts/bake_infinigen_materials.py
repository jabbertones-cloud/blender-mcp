"""Rebuild blender_addon/infinigen_materials.blend from Infinigen's own material generators.

Infinigen (Princeton University, BSD-3-Clause, github.com/princeton-vl/infinigen) needs its own Python 3.11 and Blender 4.2,
so it is not a dependency of the add-on. This keeps its finished node trees and names the few nodes the add-on sets:

    uv venv --python 3.11 igen && uv pip install --python igen/bin/python infinigen==1.27.0 gin-config scikit-learn psutil
    igen/bin/python scripts/bake_infinigen_materials.py blender_addon/infinigen_materials.blend
"""
import importlib
import random
import sys

import bpy
from infinigen.core.util.math import FixedSeed

# name in the library: (module, generator, seed). Seeds were picked by scoring renders, see docs/MATERIAL_DONORS.md.
PICKED = {
    "wood": ("wood.table_wood", "TableWood", 0),
    "marble": ("ceramic.marble_voronoi", "MarbleVoronoi", 1),
    "concrete": ("ceramic.concrete", "Concrete", 3),
}


def one_placement(tree):
    """Every texture reads its place through one node, so the add-on can scale the pattern and it sticks to a moving object."""
    found = [(s, link.to_socket) for n in tree.nodes if n.type in {"TEX_COORD", "NEW_GEOMETRY"} for s in n.outputs
             if s.name in {"Object", "Position"} for link in s.links]
    if not found:
        return False
    place, where = tree.nodes.new("ShaderNodeMapping"), tree.nodes.new("ShaderNodeTexCoord")
    place.name = "Placement"
    for _, target in found:
        tree.links.new(place.outputs[0], target)
    tree.links.new(where.outputs["Object"], place.inputs["Vector"])
    return True


def color(tree, name, target):
    """A named colour in place of a fixed one."""
    node = tree.nodes.new("ShaderNodeRGB")
    node.name = name
    node.outputs[0].default_value = target.links[0].from_node.outputs[0].default_value if target.links else target.default_value
    tree.links.new(node.outputs[0], target)


kept = set()
for name, (module, generator, seed) in PICKED.items():
    with FixedSeed(seed):
        random.seed(seed)
        made = getattr(importlib.import_module(f"infinigen.assets.materials.{module}"), generator)().generate()
    made.name = f"infinigen_{name}"
    tree = made.node_tree
    inner = next((n.node_tree for n in tree.nodes if n.type == "GROUP"), tree)
    assert one_placement(inner), f"{name} has no coordinates to scale"
    shader = next((n for n in inner.nodes if n.type == "BSDF_PRINCIPLED"))
    source = shader.inputs["Base Color"].links[0].from_node
    if name == "marble":  # a ramp from stone to vein; a mix keeps its shape and takes any two colours
        ramp, mix = source, tree.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        a, b = [s for s in mix.inputs if s.type == "RGBA"]
        tree.links.new(ramp.outputs["Color"], mix.inputs[0])
        a.default_value, b.default_value = (0, 0, 0, 1), (1, 1, 1, 1)
        color(tree, "Color 2", a)
        color(tree, "Color 1", b)
        tree.links.new(next(s for s in mix.outputs if s.type == "RGBA"), shader.inputs["Base Color"])
    elif name == "wood":
        a, b = [s for s in source.inputs if s.type == "RGBA"]
        color(tree, "Color 1", a)
        color(tree, "Color 2", b)
    else:
        color(tree, "Color 1", next(n for n in tree.nodes if n.type == "GROUP").inputs["Base Color"])
    kept.add(made)
bpy.data.libraries.write(sys.argv[1], kept, fake_user=True, compress=True)
print("wrote", sorted(m.name for m in kept))
