"""Synthetic pinned-extension context tests; never run a real chronicle.
Use Blender --background --factory-startup --disable-autoexec
 --python-exit-code 1 --python this_file.py -- /path/to/blender_replay
The installed GPL extension is imported separately, not copied into this repo.
"""
import hashlib
import importlib
import json
from pathlib import Path
import sys
from types import ModuleType

import bpy
import bmesh

if not bpy.app.background or bpy.data.filepath:
    raise RuntimeError("Run on an unsaved disposable background factory scene only")

root = Path(sys.argv[sys.argv.index("--") + 1]).resolve(strict=True)
# Git blob IDs from sabetAI/blender-replay@160c840faf74db0c9f7b4dcd3ef5f7726577fcb0.
pins = {
    "state.py": "87f90e23c87ef02f999e88fff0dfda7965a2866e",
    "core.py": "c863310faeebe07d814f450bfa2a2d47e29bf1c9",
    "serialization.py": "ff6e1dd76527fb01c28c7789347d6270a2f7fade",
}
for name, digest in pins.items():
    data = (root / name).read_bytes()
    assert hashlib.sha1(("blob %d\0" % len(data)).encode() + data).hexdigest() == digest

package = ModuleType("pinned_replay_fixture")
package.__path__ = [str(root)]
sys.modules[package.__name__] = package
state = importlib.import_module(package.__name__ + ".state")

bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
bpy.ops.mesh.primitive_cube_add()
obj = bpy.context.object
obj.name = "SelectionFixture"
bpy.ops.object.mode_set(mode="EDIT")
bpy.context.tool_settings.mesh_select_mode = (False, False, True)
bpy.ops.mesh.select_all(action="DESELECT")
bm = bmesh.from_edit_mesh(obj.data)
bm.faces.ensure_lookup_table()
face = bm.faces[0]
face.select_set(True)
bm.select_history.clear()
bm.select_history.add(face)
bmesh.update_edit_mesh(obj.data)
snapshot = state.capture_context(bpy.context)
before = state.capture_mesh_state(obj, 1000)
bpy.ops.mesh.select_all(action="DESELECT")
cleared = state.capture_context(bpy.context)
after_clear = state.capture_mesh_state(obj, 1000)
assert cleared["mesh_selection"] != snapshot["mesh_selection"]
assert before["digest"] == after_clear["digest"]
warnings = state.apply_context(bpy.context, snapshot)
after = state.capture_context(bpy.context)
assert warnings == []
assert after == snapshot, (after, snapshot)
assert state.capture_mesh_state(obj, 1000)["digest"] == before["digest"]

# Negative controls: the upstream helper is not an untrusted-input validator.
# Do not admit unchecked imported indices even if it returns no warnings.
invalid = dict(snapshot)
invalid["mesh_selection"] = {
    "vertices": [], "edges": [], "faces": [-1],
    "select_mode": [False, False, True],
}
warnings = state.apply_context(bpy.context, invalid)
negative = state.capture_context(bpy.context)["mesh_selection"]["faces"]
assert negative and not warnings, (negative, warnings)
invalid["mesh_selection"]["faces"] = [99999]
warnings = state.apply_context(bpy.context, invalid)
out_of_range = state.capture_context(bpy.context)["mesh_selection"]["faces"]
assert out_of_range == [] and not warnings
print("DONOR_SELECTION_RESULT=" + json.dumps({
    "version": bpy.app.version_string,
    "build": bpy.app.build_hash.decode(),
    "exact_context_roundtrip": True,
    "same_geometry_digest_different_selection": True,
    "negative_index_accepted_without_warning": True,
    "out_of_range_index_ignored_without_warning": True,
    "private_recordings_read": 0,
    "pins": pins,
}, sort_keys=True))
