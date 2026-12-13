# Isolated synthetic geometry differential. No real recordings, saved scenes or UI.
import bpy, bmesh, math, json
from mathutils import Vector, Euler
from pathlib import Path

# Refuse to touch a user's interactive or saved scene.
if not bpy.app.background or bpy.data.filepath:
    raise RuntimeError('Run on an unsaved disposable background factory scene only')
# Load exact checked-in trusted bridge functions without starting its socket server.
import ast
source = Path(__file__).resolve().parents[1] / "blender_addon/openclaw_blender_bridge.py"
names = {"handle_create_object", "handle_modify_object", "handle_mesh_edit", "handle_apply_modifier"}
tree = ast.parse(source.read_text(), filename=str(source))
selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
assert {node.name for node in selected} == names
exec(compile(ast.Module(body=selected, type_ignores=[]), str(source), "exec"), globals())


def reset():
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)
    for m in list(bpy.data.meshes):
        if m.users==0: bpy.data.meshes.remove(m)

def seed():
    reset()
    bpy.ops.mesh.primitive_cube_add()
    o=bpy.context.object; o.name='Fixture'
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.context.tool_settings.mesh_select_mode=(False,False,True)
    bpy.ops.mesh.select_all(action='DESELECT')
    bm=bmesh.from_edit_mesh(o.data)
    f=max(bm.faces,key=lambda x:x.calc_center_median().z)
    f.select_set(True)
    bm.select_history.add(f)
    bmesh.update_edit_mesh(o.data)
    bpy.ops.object.mode_set(mode='OBJECT')
    return o

def synthetic_coordinate_signature(mesh):
    """Diagnostic oracle for this unique-coordinate synthetic fixture only.
    Keep ordered/indexed checks separate: equality here cannot license index reuse.
    """
    xyz = [tuple(round(float(n), 6) for n in v.co) for v in mesh.vertices]
    if len(set(xyz)) != len(xyz):
        return None
    def cycle(items):
        items = tuple(items)
        return min(items[i:] + items[:i] for i in range(len(items)))
    edges = sorted((tuple(sorted(xyz[i] for i in e.vertices)), bool(e.select)) for e in mesh.edges)
    faces = []
    for f in mesh.polygons:
        corners = []
        for i in f.loop_indices:
            uv = tuple((layer.name, tuple(round(float(n), 6) for n in layer.data[i].uv))
                       for layer in mesh.uv_layers)
            corners.append((xyz[mesh.loops[i].vertex_index], uv))
        faces.append((cycle(corners), f.material_index, bool(f.use_smooth), bool(f.select)))
    return (sorted((xyz[v.index], bool(v.select)) for v in mesh.vertices), edges, sorted(faces))

def snap(o):
    if o.mode=='EDIT': bpy.ops.object.mode_set(mode='OBJECT')
    m=o.data
    r=lambda v:tuple(round(float(x),6) for x in v)
    geo=(tuple(r(v.co) for v in m.vertices),
         tuple(tuple(e.vertices) for e in m.edges),
         tuple(tuple(f.vertices) for f in m.polygons))
    surface=(tuple((f.material_index,f.use_smooth) for f in m.polygons),
             tuple((uv.name,tuple(r(x.uv) for x in uv.data)) for uv in m.uv_layers))
    selection=(tuple(v.index for v in m.vertices if v.select),tuple(e.index for e in m.edges if e.select),tuple(f.index for f in m.polygons if f.select))
    return {"geometry":geo,"surface":surface,"selection":selection,"transform":(r(o.location),r(o.rotation_euler),r(o.scale)),"modifier":tuple((x.type,x.name) for x in o.modifiers),"counts":(len(m.vertices),len(m.edges),len(m.polygons)), "coordinate_signature":synthetic_coordinate_signature(m)}

def native(op):
    bpy.ops.object.mode_set(mode='EDIT')
    result=op()
    assert 'FINISHED' in result, result

rows=[]
def compare(name,reference,candidate,expect):
    try:
        a=seed(); ra=reference(a); x=snap(a)
        b=seed(); rb=candidate(b); y=snap(b)
        if isinstance(rb,dict) and 'error' in rb: raise RuntimeError(rb['error'])
        fields={k:x[k]==y[k] for k in ('geometry','surface','selection','transform','modifier')}
        eq=all(fields.values())
        semantic = (x["coordinate_signature"] is not None and
                    x["coordinate_signature"] == y["coordinate_signature"] and
                    fields["transform"] and fields["modifier"])
        rows.append({"test":name,"expected_equivalent":expect,"equivalent":eq,"coordinate_keyed_equivalent":semantic,"matches":fields,"expected_counts":x['counts'],"actual_counts":y['counts'],"pass":eq==expect})
    except Exception as e: rows.append({"test":name,"pass":False,"error":str(e)})

def mesh(action,**kw):
    return lambda o:handle_mesh_edit({"object_name":o.name,"action":action,**kw})

def extrude(v):
    return lambda o:native(lambda:bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value":v}))

compare("extrude_selected_default_all_is_wrong",extrude((0,0,0.5)),mesh("extrude",value=0.5),False)
compare("extrude_selected_keep",extrude((0,0,0.5)),mesh("extrude",select_mode="keep",value=0.5),True)
compare("extrude_x_not_representable",extrude((0.5,0,0)),mesh("extrude",select_mode="keep",value=0.5),False)
compare("inset_selected_keep",lambda o:native(lambda:bpy.ops.mesh.inset(thickness=0.2,depth=0.05)),mesh("inset",select_mode="keep",thickness=0.2,depth=0.05),True)
compare("delete_selected_face_keep",lambda o:native(lambda:bpy.ops.mesh.delete(type='ONLY_FACE')),mesh("delete",select_mode="keep",delete_type="ONLY_FACE"),True)
compare("delete_selected_face_default_all_is_wrong",lambda o:native(lambda:bpy.ops.mesh.delete(type='ONLY_FACE')),mesh("delete",delete_type="ONLY_FACE"),False)
compare("edit_translate_is_not_object_transform",lambda o:native(lambda:bpy.ops.transform.translate(value=(0,0,0.5))),lambda o:handle_modify_object({"name":o.name,"location":[0,0,0.5]}),False)
compare("edit_resize_is_not_object_scale",lambda o:native(lambda:bpy.ops.transform.resize(value=(0.7,0.7,0.7))),lambda o:handle_modify_object({"name":o.name,"scale":[0.7]*3}),False)
compare("edit_rotate_is_not_object_rotation",lambda o:native(lambda:bpy.ops.transform.rotate(value=0.4,orient_axis='Z')),lambda o:handle_modify_object({"name":o.name,"rotation":[0,0,math.degrees(0.4)]}),False)
compare("object_translation_matches",lambda o:bpy.ops.transform.translate(value=(0,0,0.5)),lambda o:handle_modify_object({"name":o.name,"location":[0,0,0.5]}),True)
compare("modifier_add_default_subsurf",lambda o:bpy.ops.object.modifier_add(type='SUBSURF'),lambda o:handle_apply_modifier({"object_name":o.name,"action":"add","modifier_type":"SUBSURF","modifier_name":"Subdivision"}),True)
compare("empty_selection_is_not_successful_geometry",extrude((0,0,0.5)),mesh("extrude",select_mode="none",value=0.5),False)

# These compare exact native/bridge calls, not automatic lesson replay.
# Headless loop cut may poll true but cancel. Treat it as a blocked
# reconstruction, and detect a bridge success claim without a geometry change.
for offset in (0.0, 0.4):
    o=seed()
    bpy.ops.object.mode_set(mode="EDIT")
    result=bpy.ops.mesh.loopcut_slide(MESH_OT_loopcut={"number_cuts":1,"edge_index":0},TRANSFORM_OT_edge_slide={"value":offset})
    bpy.ops.object.mode_set(mode="OBJECT")
    rows.append({"test":"loopcut_native_context_"+str(offset),"pass":"CANCELLED" in result,
                 "native_result":sorted(result),"reconstruction":"blocked"})
o=seed(); before=snap(o)
result=mesh("loop_cut",select_mode="keep",cuts=1,edge_index=0)(o)
after=snap(o)
rows.append({"test":"loopcut_bridge_false_success","pass":before["geometry"]==after["geometry"] and result.get("loop_cuts")==1,
             "geometry_unchanged":before["geometry"]==after["geometry"],"reported_loop_cuts":result.get("loop_cuts")})

def primitive(size, bridge_size):
    reset(); bpy.ops.mesh.primitive_cube_add(size=size); x=snap(bpy.context.object)
    reset(); handle_create_object({"type":"cube","size":bridge_size}); y=snap(bpy.context.object)
    return x["geometry"]==y["geometry"] and x["surface"]==y["surface"]

rows.append({"test":"primitive_explicit_size_matches","pass":primitive(3.5,3.5)})
rows.append({"test":"primitive_omitted_size_is_wrong","pass":not primitive(3.5,2.0)})

# Geometry digest alone is not a selection oracle.
o=seed(); x=snap(o); bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='DESELECT'); bpy.ops.object.mode_set(mode='OBJECT'); y=snap(o)
rows.append({"test":"same_geometry_different_selection","pass":x["geometry"]==y["geometry"] and x["selection"]!=y["selection"],"geometry_equal":x["geometry"]==y["geometry"],"selection_equal":x["selection"]==y["selection"]})
# Do not treat coincident coordinate vertices as unambiguous identity.
reset()
mesh_data=bpy.data.meshes.new("CoincidentFixture")
mesh_data.from_pydata([(0,0,0),(0,0,0),(1,0,0)],[],[])
rows.append({"test":"coordinate_diagnostic_rejects_coincident_vertices","pass":synthetic_coordinate_signature(mesh_data) is None})
bpy.data.meshes.remove(mesh_data)
# UI-only poll is checked without attempting to click or launch a UI.
o=seed(); bpy.ops.object.mode_set(mode='EDIT')
rows.append({"test":"viewport_operator_poll","pass":True,"select_poll":bool(bpy.ops.view3d.select.poll()),"box_poll":bool(bpy.ops.view3d.select_box.poll()),"loopcut_poll":bool(bpy.ops.mesh.loopcut_slide.poll())})
bpy.ops.object.mode_set(mode='OBJECT')
print("FIXTURE_RESULT="+json.dumps({"version":bpy.app.version_string,"build_hash":bpy.app.build_hash.decode(),"rows":rows,"passed":sum(r["pass"] for r in rows),"total":len(rows)},sort_keys=True))


assert all(r["pass"] for r in rows), "Native differential failed"
