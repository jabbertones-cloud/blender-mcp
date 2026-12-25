#!/usr/bin/env python3
"""Does every advertised argument reach code that reads it? Reads the source only; takes about a second.

This is the fault behind 16 material presets that all came out the same grey and three camera moves that never
moved: the schema offered an argument, the handler ignored it, and the call still said "ok".
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server.capability_registry import registry  # noqa: E402

ADDON_FILES = ("openclaw_blender_bridge", "new_handlers_phase5", "quality_handlers", "match_handlers", "human_activity")
INSTALLERS = ("setup.sh", "install_addon.sh")
# Capabilities the server translates before the bridge sees them, and the functions that read their arguments.
ADAPTERS = {
    "product.material": ["_material_arguments"],
    "product.animation": ["_execute_product"],
    "scene.semantic_place": ["_semantic_place"],
    "scene.dimensions": ["_execute_spatial_adapter"],
    "scene.floor_plan": ["_execute_spatial_adapter"],
    "scene.spatial_query": ["_execute_spatial_adapter"],
}
SPATIAL_COMMANDS = ("spatial_raycast", "spatial_bbox_world", "spatial_check_collision", "spatial_find_placement",
                    "spatial_movement_range", "spatial_scene_bounds")
# Read by a handler for the server's or the add-on's own use, on purpose not offered to the model.
INTERNAL = {"product.lighting": {"definition"}, "scene.diagnostics": {"object_limit"}, "scene.inspect": {"name"}}


def functions(path: Path) -> dict[str, ast.FunctionDef]:
    return {n.name: n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.FunctionDef)}


def reads(function: ast.FunctionDef, name: str, known: dict[str, ast.FunctionDef]) -> set[str]:
    """String keys that a function takes out of the dict called `name`, following it into helpers it is passed to."""
    found: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Attribute) and node.func.attr in {"get", "pop"} and node.args
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == name
                    and isinstance(node.args[0], ast.Constant)):
                found.add(node.args[0].value)
            helper = known.get(node.func.id) if isinstance(node.func, ast.Name) else None
            if helper is not None and helper is not function:
                for position, argument in enumerate(node.args):
                    if isinstance(argument, ast.Name) and argument.id == name and position < len(helper.args.args):
                        found |= reads(helper, helper.args.args[position].arg, known)
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == name
              and isinstance(node.slice, ast.Constant)):
            found.add(node.slice.value)
        elif (isinstance(node, ast.Compare) and isinstance(node.left, ast.Constant)
              and any(isinstance(c, ast.Name) and c.id == name for c in node.comparators)):
            found.add(node.left.value)
    return found


def handlers() -> dict[str, tuple[ast.FunctionDef, dict]]:
    table = {}
    for stem in ADDON_FILES:  # later files override earlier ones, as they do when the add-on loads
        path = ROOT / "blender_addon" / f"{stem}.py"
        known = functions(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and isinstance(value, ast.Name) and value.id in known:
                        table[key.value] = (known[value.id], known)
    return table


def problems() -> list[str]:
    table, executor = handlers(), functions(ROOT / "server" / "capability_executor.py")
    out = []
    for key in registry.keys():
        capability = registry.resolve_tool(key)
        declared = set(capability.input_schema.get("properties", {}))
        used: set[str] = set()
        for name in ADAPTERS.get(key, []):
            used |= reads(executor[name], "args", executor)
        if key not in ADAPTERS:
            if capability.bridge_command not in table:
                out.append(f"{key}: no Blender handler is registered for '{capability.bridge_command}'. Register it in the "
                           f"add-on's HANDLERS table, or remove the capability.")
                continue
            function, known = table[capability.bridge_command]
            used |= reads(function, "params", known)
        if key == "scene.spatial_query":
            for command in SPATIAL_COMMANDS:
                used |= reads(table[command][0], "params", table[command][1])
        ignored = sorted(declared - used)
        if ignored:
            out.append(f"{key}: offers {ignored} but no code reads them, so a caller's value is dropped and the call still says "
                       f"ok. Make the handler use them, or list them under 'remove' in config/capability-schema-overlays.json.")
        if key not in ADAPTERS:
            hidden = sorted(used - declared - INTERNAL.get(key, set()))
            if hidden:
                out.append(f"{key}: the handler reads {hidden} but the schema does not offer them, so callers are refused. Add "
                           f"them under 'add' in config/capability-schema-overlays.json.")
    return out


def installer_problems() -> list[str]:
    """A module that an installer forgets is missing only on the user's machine, where its commands are then unknown."""
    source = (ROOT / "blender_addon" / "openclaw_blender_bridge.py").read_text(encoding="utf-8")
    listed = next(ast.literal_eval(node.value) for node in ast.parse(source).body
                  if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "ADDON_FILES")
    out = [f"{name}.py is loaded by the add-on but not in its ADDON_FILES list, so a stale copy goes unnoticed. Add it there."
           for name in ADDON_FILES if f"{name}.py" not in listed]
    for script in INSTALLERS:
        text = (ROOT / script).read_text(encoding="utf-8")
        out += [f"{script} does not copy blender_addon/{name}, so a fresh install lacks it. Add a cp line." for name in listed
                if f'"$ADDON_SRC_DIR/{name}"' not in text]
    return out


def workflow_problems() -> list[str]:
    """Arguments that a fitting workflow offers but no code reads."""
    from server import reference_fit
    path = ROOT / "server" / "reference_fit.py"
    known = functions(path)
    readers = {"workflow.reference_fit": "_still", "workflow.reference_fit_motion": "_motion", "workflow.reference_frames": "_frames"}
    out = []
    for key, name in readers.items():
        used = reads(known[name], "args", known) | reads(known["execute"], "args", known)
        used |= {node.value for node in ast.walk(known[name]) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        ignored = sorted(set(reference_fit.SCHEMAS[key]["properties"]) - used)
        if ignored:
            out.append(f"{key}: offers {ignored} but {name}() never reads them. Use them or take them out of SCHEMAS.")
    return out


if __name__ == "__main__":
    found = problems() + installer_problems() + workflow_problems()
    for line in found:
        print("FAIL", line)
    print(f"{len(found)} contract fault(s) in {len(registry.keys())} capabilities")
    raise SystemExit(bool(found))
