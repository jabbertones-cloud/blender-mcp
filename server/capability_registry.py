"""Canonical, MCP-independent capability registry for Blender dispatch."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, asdict, field
import json
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

from jsonschema import Draft202012Validator

try:
    from server.capability_router import CAPABILITIES, rank_capabilities
except ModuleNotFoundError:
    from capability_router import CAPABILITIES, rank_capabilities


class CapabilityNotFound(KeyError):
    pass


_GENERIC_SCHEMA = {"type": "object", "additionalProperties": True}
_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "config" / "capability-schemas.json"


def _load_schema_overrides() -> dict[str, dict]:
    try:
        data = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot load capability schemas from {_SCHEMA_PATH}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"capability schema file must contain an object: {_SCHEMA_PATH}")
    return data


_OVERLAY_PATH = _SCHEMA_PATH.with_name("capability-schema-overlays.json")


def _load_overlays() -> dict[str, dict]:
    data = json.loads(_OVERLAY_PATH.read_text(encoding="utf-8"))
    return {key: value for key, value in data.items() if not key.startswith("_")}


_SCHEMA_OVERRIDES = _load_schema_overrides()
_SCHEMA_OVERLAYS = _load_overlays()


class CapabilityArgumentsInvalid(ValueError):
    pass


def _schema_for(key: str) -> dict:
    schema = _SCHEMA_OVERRIDES.get(key)
    if not isinstance(schema, dict):
        raise RuntimeError(f"guided capability '{key}' has no generated input schema")
    overlay = _SCHEMA_OVERLAYS.get(key, {})
    removed = set(overlay.get("remove", ()))
    properties = {name: spec for name, spec in schema.get("properties", {}).items() if name not in removed}
    properties.update(overlay.get("add", {}))
    # Every argument is declared, so an undeclared one is a mistake. Handlers would drop it without a word.
    return {**schema, "properties": properties, "additionalProperties": False}


@dataclass(frozen=True)
class Capability:
    key: str
    family: str
    description: str
    bridge_command: str
    mcp_name: str
    input_schema: dict = field(default_factory=lambda: dict(_GENERIC_SCHEMA))
    aliases: Tuple[str, ...] = ()
    tags: Tuple[str, ...] = ()
    mutates_scene: bool = True
    # Addon-boundary metadata (2026-11-17, taught from the artist's files +
    # operator-level addon research): an addon's bl_idname existing does NOT
    # make it a capability. These fields state the real execution boundary.
    requires_gui: bool = False
    requires_addon_enabled: str = ""
    state_setup: str = ""


_KEY_OVERRIDES = {
    "blender_get_scene_info": "scene.info", "blender_get_object_data": "scene.object_info",
    "blender_create_object": "scene.create_object", "blender_modify_object": "scene.modify_object",
    "blender_apply_modifier": "model.modifier", "blender_boolean_operation": "model.boolean",
    "blender_mesh_edit": "model.mesh_edit", "blender_sculpt": "model.sculpt", "blender_geometry_nodes": "model.geometry_nodes",
    "blender_set_material": "scene.set_material", "blender_shader_nodes": "material.shader_nodes", "blender_procedural_material": "material.procedural",
    "blender_uv_unwrap": "uv.unwrap", "blender_uv_operations": "uv.manage", "blender_texture_bake": "material.texture_bake",
    "blender_scene_lighting": "scene.lighting_preset", "blender_product_lighting": "product.lighting", "blender_set_world": "scene.world",
    "blender_product_material": "product.material", "blender_product_camera": "product.camera", "blender_camera_advanced": "scene.camera",
    "blender_render": "scene.render", "blender_set_render_settings": "scene.render_settings", "blender_product_render_setup": "product.render_setup",
    "blender_render_quality_audit": "scene.render_audit", "blender_semantic_place": "scene.semantic_place", "blender_spatial": "scene.spatial_query",
    "blender_dimensions": "scene.dimensions", "blender_floor_plan": "scene.floor_plan", "blender_set_keyframe": "animation.keyframe",
    "blender_advanced_animation": "animation.advanced", "blender_product_animation": "product.animation", "blender_armature_operations": "rig.armature",
    "blender_constraint_operations": "rig.constraint", "blender_physics": "physics.rigid_body", "blender_cloth_simulation": "physics.cloth",
    "blender_fluid_simulation": "physics.fluid", "blender_import_file": "io.import", "blender_export_file": "io.export", "blender_save_file": "io.save",
    "blender_cleanup": "scene.cleanup", "blender_scene_template": "scene.template", "blender_forensic_scene": "workflow.forensic_scene",
    "blender_polyhaven": "assets.polyhaven", "blender_sketchfab": "assets.sketchfab", "blender_hyper3d": "generation.hyper3d", "blender_hunyuan3d": "generation.hunyuan3d",
    "blender_duplicate_object": "object.duplicate", "blender_parent_objects": "object.parent", "blender_manage_collection": "scene.collections",
    "blender_curve_operations": "model.curve", "blender_shape_keys": "animation.shape_keys", "blender_weight_paint": "rig.weight_paint",
    "blender_particle_system": "physics.particles", "blender_force_field": "physics.force_field", "blender_text_object": "scene.text",
    "blender_compositor": "render.compositor", "blender_image_operations": "image.manage", "blender_clear_keyframes": "animation.clear",
    "blender_scene_operations": "scene.manage",
    "blender_scene_context": "scene.context", "blender_scene_inspect": "scene.inspect", "blender_mesh_inspect": "mesh.inspect",
    "blender_rna_search": "runtime.rna_search", "blender_rna_describe": "runtime.rna_describe",
    "blender_light": "scene.light", "blender_color_management": "scene.color_management",
    "blender_scene_health": "scene.health", "blender_drain_human_activity": "scene.human_activity",
}

# MCP-side wrappers must advertise the real addon boundary they ultimately use.
# Dynamic adapters are executed in capability_executor.py; bridge_command records
# a real registered handler used by that adapter rather than a fictional socket name.
_BRIDGE_COMMAND_OVERRIDES = {
    "product.material": "product_material",
    "product.lighting": "product_lighting",
    "product.camera": "product_camera",
    "product.render_setup": "product_render_setup",
    "product.animation": "execute_python",
    "scene.spatial_query": "spatial_scene_bounds",
    "scene.dimensions": "dimensions_estimate",
    "scene.floor_plan": "floor_plan_data",
}

# The fat MCP still owns integrations that do not have an addon command or a
# canonical adapter yet. Do not advertise them through guided execution.
_GUIDED_EXCLUDED_MCP = {"blender_hyper3d"}

_FAMILY_OVERRIDES = {"model": "create", "transform": "mutate", "product-viz": "product", "uv": "uv", "io": "io", "workflow": "mutate", "spatial": "spatial"}
_SPECIFIC_FAMILIES = {
    "scene.create_object": "create", "scene.modify_object": "mutate", "scene.delete_object": "mutate",
    "scene.lighting_preset": "lighting", "product.lighting": "lighting", "scene.world": "world",
    "scene.set_material": "material", "material.shader_nodes": "material", "material.procedural": "material", "material.texture_bake": "material",
    "scene.info": "inspect", "scene.object_info": "inspect", "scene.diagnostics": "inspect", "scene.render": "render", "scene.render_settings": "render", "scene.render_audit": "render",
    "scene.camera": "camera", "product.camera": "camera",
    "object.duplicate": "mutate", "object.parent": "mutate", "scene.collections": "mutate", "model.curve": "create",
    "animation.shape_keys": "animation", "rig.weight_paint": "rigging", "physics.particles": "physics", "physics.force_field": "physics",
    "scene.text": "create", "render.compositor": "render", "image.manage": "material", "animation.clear": "animation", "scene.manage": "mutate",
    "scene.light": "lighting", "scene.color_management": "render",
    "scene.health": "inspect", "scene.human_activity": "inspect",
}

# Verified addon execution boundaries (operator IDs checked against the
# addons' own source / the artist's installed copies, 2026-11-17). These are
# honest limits, not execution promises: modal or stateful addon operators
# are labelled, never advertised as headless-safe automation.
_BOUNDARY_OVERRIDES = {
    "model.geometry_nodes": {
        "state_setup": (
            "GScatter (gscatter.*) is stateful: it acts on the active scatter system, so "
            "create/configure the system via its property groups first, then call "
            "gscatter.scatter / apply_scatter_system / realize_scatter_system. Geometry-node "
            "group inputs must be set by socket NAME, never by index."
        ),
    },
    "rig.armature": {
        "state_setup": (
            "Rokoko retargeting requires a bone-map built against the source/target armatures "
            "before any transfer; the artist's rigs use generic bone names (Bone, Bone.003.L...), "
            "so never assume a Rigify-style namespace."
        ),
    },
    "model.sculpt": {
        "requires_gui": True,
        "state_setup": (
            "RetopoFlow operators (cgcookie.retopoflow*) are modal/BLOCKING VIEW_3D tools: they "
            "can only be OPENED for the artist in a GUI session, never executed as automated "
            "retopology; non-modal helpers are cgcookie.retopoflow_newtarget_cursor / "
            "_newtarget_active / _continue_active. QRemeshify runs as a job instead: set "
            "scene.quadwild_props / scene.quadpatches_props, select the target mesh, then call "
            "qremeshify.remesh."
        ),
    },
    "product.camera": {
        "requires_addon_enabled": "keentools",
        "state_setup": (
            "fSpy photo-matching: import the calibration with fspy_blender.import_project, "
            "then verify the resulting scene camera against the .fspy project before use. "
            "KeenTools face work (keentools_fb/ft/gt.*) is enable-first: the artist's own "
            "startup.py disables keentools at startup (policy, not an error), so re-enable "
            "the addon and verify the pykeentools core is present before calling any "
            "keentools operator; pin modes are modal and excluded."
        ),
    },
    "scene.human_activity": {
        "requires_gui": True,
        "state_setup": (
            "Recorder captures the window-manager operator stack, which only exists in a live "
            "GUI session (proven empty in --background mode). Consent-gated, OFF by default; "
            "drain refuses and clears when consent is off."
        ),
    },
}


class CapabilityRegistry:
    def __init__(self, capabilities: Iterable[Capability]):
        caps = list(capabilities)
        self._by_key: Dict[str, Capability] = {}
        self._by_alias: Dict[str, Capability] = {}
        bridge_counts = Counter(cap.bridge_command for cap in caps)
        for cap in caps:
            if cap.key in self._by_key:
                raise ValueError(f"duplicate capability key: {cap.key}")
            self._by_key[cap.key] = cap
            names = [cap.key, cap.mcp_name, *cap.aliases]
            if bridge_counts[cap.bridge_command] == 1:
                names.append(cap.bridge_command)
            for name in names:
                normalized = str(name).strip().lower()
                existing = self._by_alias.get(normalized)
                if existing and existing.key != cap.key:
                    raise ValueError(f"ambiguous capability alias: {name}")
                self._by_alias[normalized] = cap

    def resolve_tool(self, name: str) -> Capability:
        cap = self._by_alias.get((name or "").strip().lower())
        if not cap:
            raise CapabilityNotFound(f"Unknown capability '{name}'. Re-search capabilities; do not guess a tool name.")
        return cap

    def route_intent(self, intent: str) -> Capability:
        text = " ".join((intent or "").lower().replace("'s", " is").split())
        if any(x in text for x in ("what is in the scene", "what's in the scene", "inspect scene", "scene info")):
            return self._by_key["scene.info"]
        if any(x in text for x in ("scene health", "health check", "missing files", "missing textures", "missing texture", "preflight", "pre-flight")):
            return self._by_key["scene.health"]
        if any(x in text for x in ("add a cube", "add cube", "create a cube", "create cube", "add a sphere", "create a sphere", "add a cylinder", "create a cylinder")):
            return self._by_key["scene.create_object"]
        if any(x in text for x in ("three point light", "three-point light", "three point lighting", "studio lighting")):
            return self._by_key["scene.lighting_preset"]
        if any(x in text for x in ("delete ", "remove the", "remove default cube")):
            return self._by_key["scene.delete_object"]
        if any(x in text for x in ("hdri", "world background", "environment background")):
            return self._by_key["scene.world"]
        if "camera" in text and any(x in text for x in ("move", "position", "lens", "dof", "depth of field", "frame")):
            return self._by_key["scene.camera"]
        if any(x in text for x in ("chrome", "metal material", "make it metallic")):
            return self._by_key["scene.set_material"]
        for row in rank_capabilities(intent, limit=8):
            try:
                return self.resolve_tool(row["tool"])
            except CapabilityNotFound:
                continue
        return self._by_key["scene.info"]

    def search_capabilities(self, query: str, limit: int = 8) -> List[dict]:
        primary = self.route_intent(query)
        rows = [{"key": primary.key, "family": primary.family, "description": primary.description, "score": 100.0, "reason": ["deterministic family-first route"]}]
        seen = {primary.key}
        for row in rank_capabilities(query, limit=max(limit * 2, 8)):
            try:
                cap = self.resolve_tool(row["tool"])
            except CapabilityNotFound:
                continue
            if cap.key in seen:
                continue
            seen.add(cap.key)
            rows.append({"key": cap.key, "family": cap.family, "description": cap.description, "score": row.get("score"), "reason": row.get("reasons", [])})
            if len(rows) >= limit:
                break
        return rows

    def get_capability_schema(self, key: str) -> dict:
        return asdict(self.resolve_tool(key))

    def validate_arguments(self, key: str, params: dict | None) -> dict:
        cap = self.resolve_tool(key)
        # null means "leave it alone"; handlers that test `"x" in params` would otherwise try to apply None.
        payload = {name: value for name, value in (params or {}).items() if value is not None}
        allowed = list(cap.input_schema.get("properties", {}))
        unknown = [name for name in payload if name not in allowed]
        if unknown:
            import difflib
            guess = difflib.get_close_matches(unknown[0], allowed, n=1, cutoff=0.5)
            raise CapabilityArgumentsInvalid(
                f"'{cap.key}' has no argument {', '.join(repr(name) for name in unknown)}. Nothing was changed. "
                + (f"Did you mean '{guess[0]}'? " if guess else "")
                + f"Valid arguments: {', '.join(allowed) or 'none'}."
            )
        validator = Draft202012Validator(cap.input_schema)
        errors = sorted(validator.iter_errors(payload), key=lambda err: list(err.path))
        if errors:
            err = errors[0]
            location = ".".join(str(part) for part in err.path) or "<root>"
            raise CapabilityArgumentsInvalid(
                f"Invalid arguments for '{cap.key}' at {location}: {err.message}"
            )
        return payload

    def execute(self, key: str, params: dict, send_command):
        cap = self.resolve_tool(key)
        payload = self.validate_arguments(key, params)
        return send_command(cap.bridge_command, payload)

    def keys(self) -> Tuple[str, ...]:
        return tuple(self._by_key)


def _build_registry() -> CapabilityRegistry:
    caps = []
    for source in CAPABILITIES:
        if source.tool in _GUIDED_EXCLUDED_MCP:
            continue
        key = _KEY_OVERRIDES.get(source.tool, source.tool.removeprefix("blender_").replace("_", ".", 1))
        family = _SPECIFIC_FAMILIES.get(key, _FAMILY_OVERRIDES.get(source.family, source.family))
        bridge_command = _BRIDGE_COMMAND_OVERRIDES.get(key, source.command)
        aliases = (source.command, *source.positive) if source.command != bridge_command else tuple(source.positive)
        boundary = _BOUNDARY_OVERRIDES.get(key, {})
        caps.append(Capability(key=key, family=family, description=source.purpose, bridge_command=bridge_command, mcp_name=source.tool, input_schema=_schema_for(key), aliases=aliases, tags=(source.family,), mutates_scene=source.mutates_scene, requires_gui=boundary.get("requires_gui", False), requires_addon_enabled=boundary.get("requires_addon_enabled", ""), state_setup=boundary.get("state_setup", "")))
    caps.append(Capability(key="scene.delete_object", family="mutate", description="delete one or more named scene objects", bridge_command="delete_object", mcp_name="blender_delete_object", input_schema=_schema_for("scene.delete_object"), aliases=("delete object", "remove object", "delete default cube"), tags=("objects",), mutates_scene=True))
    caps.append(Capability(
        key="scene.diagnostics",
        family="inspect",
        description="typed scene diagnostics: objects, camera/DOF, lights, world/HDRI, render engine/samples",
        bridge_command="scene_diagnostics",
        mcp_name="blender_scene_diagnostics",
        input_schema=_schema_for("scene.diagnostics"),
        aliases=("scene diagnostics", "quality diagnostics", "camera dof inspect"),
        tags=("inspect", "quality"),
        mutates_scene=False,
    ))
    return CapabilityRegistry(caps)


registry = _build_registry()
