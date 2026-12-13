"""Synthetic regression witnesses for lesson attribution (no private recording).
Expected failures pin gaps without changing the five-tool production API.
"""
import pytest
from server.recorded_lessons import compile_recording, import_recording, get_approved
import json

def obj(name="Fixture", location=(0,0,0)):
    return {"name":name,"transform":{"location":list(location),"rotation_euler":[0,0,0],"scale":[1,1,1]},"material_slots":[],"modifiers":[]}

def ctx(mode="OBJECT",name="Fixture"):
    return {"type":"context","context":{"active_object":name,"selected_objects":[name],"mode":mode}}

def checkpoint(*objects, baseline=False, meshes=None):
    return {"type":"checkpoint","baseline":baseline,"objects":list(objects),"meshes":meshes or [],"deleted_objects":[]}

def op(idname,**properties):
    return {"type":"operator","idname":idname,"properties":properties}

def compile_events(*events):
    return compile_recording({"schema_version":1,"recording_state":"stopped","events":list(events)},identifier="fixture-01",goal="Synthetic fixture",source_hash="0"*64)

def candidates(lesson,capability):
    return [s for s in lesson["steps"] if s.get("candidate_capability")==capability and s.get("confidence")=="candidate_requires_replay"]

def test_object_mode_transform_positive():
    lesson=compile_events(checkpoint(obj(),baseline=True),ctx(),op("TRANSFORM_OT_translate",value=[1,0,0]),checkpoint(obj(location=(1,0,0))))
    assert len(candidates(lesson,"scene.modify_object"))==1
    assert lesson["review"]["status"]=="draft"

@pytest.mark.xfail(strict=True, reason="edit-mode transform can incorrectly become a named-object transform candidate")
def test_edit_mode_never_promotes_object_transform():
    lesson=compile_events(checkpoint(obj(),baseline=True),ctx("EDIT_MESH"),op("TRANSFORM_OT_translate",value=[1,0,0]),checkpoint(obj(location=(1,0,0))))
    assert not candidates(lesson,"scene.modify_object")

@pytest.mark.xfail(strict=True, reason="unknown mode is currently treated as a valid supporting context")
def test_missing_context_cannot_promote_transform():
    lesson=compile_events(checkpoint(obj(),baseline=True),op("TRANSFORM_OT_translate",value=[1,0,0]),checkpoint(obj(location=(1,0,0))))
    assert not candidates(lesson,"scene.modify_object")

@pytest.mark.xfail(strict=True, reason="active/selected object mismatch is not checked")
def test_unrelated_object_is_not_attributed_to_transform():
    lesson=compile_events(checkpoint(obj("Fixture"),obj("Other"),baseline=True),ctx(),op("TRANSFORM_OT_translate",value=[1,0,0]),checkpoint(obj("Other",location=(1,0,0))))
    assert not candidates(lesson,"scene.modify_object")

@pytest.mark.xfail(strict=True, reason="cube size is not propagated from recorded operator properties")
def test_creation_size_is_preserved():
    lesson=compile_events(ctx(),op("MESH_OT_primitive_cube_add",size=3.5,location=[0,0,0]),checkpoint(obj()))
    found=candidates(lesson,"scene.create_object")
    assert found and found[0]["candidate_arguments"]["size"]==3.5

@pytest.mark.xfail(strict=True, reason="a later context event does not fence the pending operator")
def test_context_boundary_prevents_stale_attribution():
    lesson=compile_events(checkpoint(obj(),baseline=True),ctx(),op("TRANSFORM_OT_translate",value=[1,0,0]),checkpoint(),ctx("EDIT_MESH"),checkpoint(obj(location=(1,0,0))))
    assert not candidates(lesson,"scene.modify_object")

@pytest.mark.xfail(strict=True, reason="selection-only context is not retained as evidence steps")
def test_selection_only_context_has_evidence():
    a=ctx("EDIT_MESH");a["context"]["mesh_selection"]={"vertices":[0],"edges":[],"faces":[],"select_mode":[True,False,False]}
    b=ctx("EDIT_MESH");b["context"]["mesh_selection"]={"vertices":[1],"edges":[],"faces":[],"select_mode":[True,False,False]}
    lesson=compile_events(a,op("VIEW3D_OT_select"),b)
    assert any(s["kind"]=="selection_change" and s["evidence_event"]==2 for s in lesson["steps"])

def test_segment_boundary_does_not_reuse_previous_operator():
    lesson=compile_events(checkpoint(obj(),baseline=True),ctx(),op("TRANSFORM_OT_translate"),{"type":"segment"},checkpoint(obj(location=(2,0,0))))
    assert not candidates(lesson,"scene.modify_object")

def test_imported_draft_not_discoverable(tmp_path):
    path=tmp_path/"fixture.chronicle.json"
    path.write_text(json.dumps({"schema_version":1,"recording_state":"stopped","events":[ctx(),op("MESH_OT_primitive_cube_add"),checkpoint(obj())]}))
    lesson=import_recording(path,directory=tmp_path/"lessons",identifier="fixture-01",goal="Fixture")
    assert lesson["review"]["status"]=="draft"
    assert get_approved("lesson.fixture-01",root=tmp_path/"lessons") is None
