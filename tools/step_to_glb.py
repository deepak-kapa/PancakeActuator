"""Convert the BiPathCPG STEP assembly to a GLB for the project page.

Usage (needs `pip install cadquery-ocp numpy`):
    python tools/step_to_glb.py path/to/bipath_cpg_ral_26.STEP assets/actuator.glb 0.015
(the last argument is the mesh tolerance in mm)

- One mesh per unique part (instanced across placements), no normals
  (the viewer recomputes them), uint16/uint32 indices.
- One node per placed instance, carrying extras:
    label   : human-readable part name
    group   : explode group key
    explode : axial offset (mm, along the actuator axis) at full explode
- Root node recentres the assembly on the actuator axis and turns the
  axis horizontal (motor on -X, output on +X), like Fig. 5 of the paper.
"""
import json, math, struct, sys
import numpy as np
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.TDocStd import TDocStd_Document
from OCP.TCollection import TCollection_ExtendedString
from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool, XCAFDoc_ColorTool, XCAFDoc_ColorType
from OCP.TDF import TDF_Label
from OCP.collections import Sequence_TDF_Label
from OCP.TDataStd import TDataStd_Name
from OCP.Quantity import Quantity_Color
from OCP.IFSelect import IFSelect_RetDone
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.TopExp import TopExp_Explorer
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.BRep import BRep_Tool
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

STEP, OUT = sys.argv[1], sys.argv[2]
LIN_DEFL = float(sys.argv[3]) if len(sys.argv) > 3 else 0.03
ANG_DEFL = 0.3
GAP = 16.0  # mm between groups when fully exploded
# extra room on the motor-side face of a group, so the small idle stage is
# not hidden behind the large gear casing in the default view
GAP_BEFORE = {"idle_stage": 34.0, "carrier1": 26.0}

# part name -> (label, colour hex, metalness, roughness)
PARTS = {
    "cpg_driver_mount_pancake":          ("Driver mount",              "#c4c8cd", 0.0, 0.6),
    "cpg_motor_casing_pancake":          ("Motor casing",              "#d6dade", 0.0, 0.6),
    "cpg_motor_pancake":                 ("Motor (MAD M6C12)",         "#2c2f34", 0.3, 0.45),
    "cpg_sun_pancake":                   ("Sun gear (S1)",             "#a9d47f", 0.0, 0.5),
    "ISO 4762 M4 x 35 - 20N_ISO 4762 M4 x 35 - 20N":   ("M4 bolt",     "#9aa1a8", 0.7, 0.35),
    "ISO 10642 - M3 x 8 - 8N_ISO 10642 - M3 x 8 - 8N": ("M3 screw",    "#9aa1a8", 0.7, 0.35),
    "cpg_sec_carrier_pancake":           ("Carrier 2",                 "#4dc2b7", 0.0, 0.5),
    "cpg_planet_pancake":                ("Compound planet (P1/P2)",   "#f08a3e", 0.0, 0.5),
    "cpg_planet_bearing_pancake":        ("Planet bearing",            "#3a3e44", 0.6, 0.35),
    "cpg_gearbox_casing_pancake":        ("Gear casing (ring gear R)", "#dde0e4", 0.0, 0.6),
    "cpg_planet_pancake - Copy":         ("Idle planet (iP2)",         "#e594e6", 0.0, 0.5),
    "cpg_planet_pancake - Copy - Copy":  ("Idle sun (iS2)",            "#6a5ad0", 0.0, 0.5),
    "cpg_sun_shaft_bearing_pancake":     ("Sun shaft bearing",         "#3a3e44", 0.6, 0.35),
    "cpg_carrier_pancake":               ("Carrier 1 (output)",        "#3fb3a8", 0.0, 0.5),
    "cpg_bearing_pancake":               ("Output bearing",            "#2a2d31", 0.6, 0.35),
    "cpg_bearing_retainer_pancake":      ("Bearing retainer",          "#cfd3d8", 0.0, 0.6),
}

# Explode groups, ordered from the motor end (+Z) to the output end (-Z).
GROUP_ORDER = ["driver_mount", "motor_casing", "motor", "sun", "carrier2",
               "compound_planets", "gear_casing", "idle_stage", "carrier1",
               "output_bearing", "retainer"]
PIVOT = "gear_casing"

doc = TDocStd_Document(TCollection_ExtendedString("doc"))
rd = STEPCAFControl_Reader(); rd.SetColorMode(True); rd.SetNameMode(True)
assert rd.ReadFile(STEP) == IFSelect_RetDone
rd.Transfer(doc)
st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

def name(lab):
    a = TDataStd_Name()
    return a.Get().ToExtString() if lab.FindAttribute(TDataStd_Name.GetID_s(), a) else ""

def bbox(shape):
    b = Bnd_Box(); BRepBndLib.Add_s(shape, b)
    p, q = b.CornerMin(), b.CornerMax()
    return np.array([p.X(), p.Y(), p.Z()]), np.array([q.X(), q.Y(), q.Z()])

def trsf_matrix(trsf):
    m = np.eye(4)
    for r in range(3):
        for c in range(4):
            m[r, c] = trsf.Value(r + 1, c + 1)
    return m

free = Sequence_TDF_Label(); st.GetFreeShapes(free)
root = free.Value(1)
comps = Sequence_TDF_Label(); XCAFDoc_ShapeTool.GetComponents_s(root, comps, False)

# ---- gather instances --------------------------------------------------
inst = []
for i in range(1, comps.Length() + 1):
    c = comps.Value(i)
    ref = TDF_Label(); XCAFDoc_ShapeTool.GetReferredShape_s(c, ref)
    pname = name(ref)
    assert pname in PARTS, f"unknown part {pname!r}"
    lo, hi = bbox(XCAFDoc_ShapeTool.GetShape_s(c))
    loc = XCAFDoc_ShapeTool.GetLocation_s(c)
    inst.append(dict(idx=i, ref=ref, part=pname, lo=lo, hi=hi,
                     center=(lo + hi) / 2, mat=trsf_matrix(loc.Transformation())))

# axis centre (XY) from the gear casing; Z centre from the whole assembly
gc = next(d for d in inst if d["part"] == "cpg_gearbox_casing_pancake")
cx, cy = gc["center"][0], gc["center"][1]
zmin_all = min(d["lo"][2] for d in inst); zmax_all = max(d["hi"][2] for d in inst)
cz = (zmin_all + zmax_all) / 2

def near_axis(d, tol=3.0):
    return math.hypot(d["center"][0] - cx, d["center"][1] - cy) < tol

# ---- explode group assignment ------------------------------------------
idle_planet_xy = [d["center"][:2] for d in inst if d["part"] == "cpg_planet_pancake - Copy"]
def group_of(d):
    p = d["part"]
    simple = {
        "cpg_driver_mount_pancake": "driver_mount",
        "cpg_motor_casing_pancake": "motor_casing",
        "cpg_motor_pancake": "motor",
        "cpg_sun_pancake": "sun",
        "ISO 4762 M4 x 35 - 20N_ISO 4762 M4 x 35 - 20N": "sun",
        "ISO 10642 - M3 x 8 - 8N_ISO 10642 - M3 x 8 - 8N": "sun",
        "cpg_sec_carrier_pancake": "carrier2",
        "cpg_planet_pancake": "compound_planets",
        "cpg_gearbox_casing_pancake": "gear_casing",
        "cpg_planet_pancake - Copy": "idle_stage",
        "cpg_planet_pancake - Copy - Copy": "idle_stage",
        "cpg_carrier_pancake": "carrier1",
        "cpg_bearing_pancake": "output_bearing",
        "cpg_bearing_retainer_pancake": "retainer",
    }
    if p in simple:
        return simple[p]
    if p == "cpg_planet_bearing_pancake":
        # bearings sitting on an idle-planet axis belong to the idle stage
        on_idle = any(np.hypot(*(d["center"][:2] - xy)) < 2.0 for xy in idle_planet_xy)
        return "idle_stage" if on_idle else "compound_planets"
    if p == "cpg_sun_shaft_bearing_pancake":
        # lower one sits in Carrier 1, upper one inside the idle sun
        return "carrier1" if d["center"][2] < -40 else "idle_stage"
    raise ValueError(p)

for d in inst:
    d["group"] = group_of(d)

# ---- stacked explode offsets (along STEP Z) ------------------------------
gext = {}
for g in GROUP_ORDER:
    mem = [d for d in inst if d["group"] == g]
    assert mem, f"empty group {g}"
    gext[g] = [min(d["lo"][2] for d in mem), max(d["hi"][2] for d in mem)]
off = {PIVOT: 0.0}
p = GROUP_ORDER.index(PIVOT)
for i in range(p - 1, -1, -1):          # motor side moves +Z
    below = GROUP_ORDER[i + 1]; g = GROUP_ORDER[i]
    off[g] = max(off[below], gext[below][1] + off[below] + GAP - gext[g][0])
for i in range(p + 1, len(GROUP_ORDER)):  # output side moves -Z
    above = GROUP_ORDER[i - 1]; g = GROUP_ORDER[i]
    off[g] = min(off[above], gext[above][0] + off[above] - GAP_BEFORE.get(g, GAP) - gext[g][1])
ex_min = min(gext[g][0] + off[g] for g in GROUP_ORDER)
ex_max = max(gext[g][1] + off[g] for g in GROUP_ORDER)
shift = (ex_min + ex_max) / 2 - cz      # keep the exploded stack centred
for g in GROUP_ORDER:
    off[g] -= shift
print(f"assembled length {zmax_all - zmin_all:.1f} mm, exploded length {ex_max - ex_min:.1f} mm")
for g in GROUP_ORDER:
    print(f"  {g:17s} offset {off[g]:7.1f} mm  members {sum(d['group'] == g for d in inst)}")

# ---- mesh unique parts ----------------------------------------------------
meshes = {}  # ref tag -> (positions float32 Nx3, indices uint32 Mx3)
for d in inst:
    tag = d["ref"].Tag()
    if tag in meshes:
        continue
    shape = XCAFDoc_ShapeTool.GetShape_s(d["ref"])
    BRepMesh_IncrementalMesh(shape, LIN_DEFL, False, ANG_DEFL, True)
    P, I, base = [], [], 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        f = TopoDS.Face(exp.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is not None:
            tr = loc.Transformation()
            n = tri.NbNodes()
            pts = np.empty((n, 3))
            for k in range(1, n + 1):
                q = tri.Node(k).Transformed(tr)
                pts[k - 1] = (q.X(), q.Y(), q.Z())
            rev = f.Orientation() == TopAbs_REVERSED
            m = tri.NbTriangles()
            ids = np.empty((m, 3), dtype=np.int64)
            for k in range(1, m + 1):
                t = tri.Triangle(k)
                a, b, c = t.Value(1), t.Value(2), t.Value(3)
                ids[k - 1] = (a, c, b) if rev else (a, b, c)
            P.append(pts); I.append(ids - 1 + base); base += n
        exp.Next()
    pos = np.vstack(P).astype(np.float32)
    idx = np.vstack(I).astype(np.uint32)
    # weld exactly-coincident vertices within a part only when they share a
    # face would be needed for smooth normals; keep per-face vertices so the
    # viewer gets sharp CAD edges between faces.
    meshes[tag] = (pos, idx)

# ---- write GLB ------------------------------------------------------------
bin_chunks, buffer_views, accessors = [], [], []
def add_view(data: bytes, target):
    off_ = sum(len(c) for c in bin_chunks)
    pad = (-len(data)) % 4
    bin_chunks.append(data + b"\x00" * pad)
    buffer_views.append({"buffer": 0, "byteOffset": off_, "byteLength": len(data), "target": target})
    return len(buffer_views) - 1

def hex_rgb(h):
    h = h.lstrip("#"); return [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

materials, mat_index = [], {}
for pname, (label, hexc, metal, rough) in PARTS.items():
    mat_index[pname] = len(materials)
    materials.append({"name": label,
                      "pbrMetallicRoughness": {
                          "baseColorFactor": [srgb_to_linear(c) for c in hex_rgb(hexc)] + [1.0],
                          "metallicFactor": metal, "roughnessFactor": rough}})

gl_meshes, mesh_index = [], {}
tri_total = 0
for d in inst:
    tag = d["ref"].Tag()
    if tag in mesh_index:
        continue
    pos, idx = meshes[tag]
    pv = add_view(pos.tobytes(), 34962)
    accessors.append({"bufferView": pv, "componentType": 5126, "count": len(pos), "type": "VEC3",
                      "min": pos.min(0).tolist(), "max": pos.max(0).tolist()})
    pa = len(accessors) - 1
    if len(pos) < 65536:
        iv = add_view(idx.astype(np.uint16).tobytes(), 34963); ct_ = 5123
    else:
        iv = add_view(idx.tobytes(), 34963); ct_ = 5125
    accessors.append({"bufferView": iv, "componentType": ct_, "count": idx.size, "type": "SCALAR"})
    ia = len(accessors) - 1
    mesh_index[tag] = len(gl_meshes)
    gl_meshes.append({"name": PARTS[d["part"]][0],
                      "primitives": [{"attributes": {"POSITION": pa}, "indices": ia,
                                      "material": mat_index[d["part"]]}]})
    tri_total += len(idx)

nodes = [None]  # 0 = root
children = []
for d in inst:
    label = PARTS[d["part"]][0]
    nodes.append({"name": f"{label} #{d['idx']}",
                  "mesh": mesh_index[d["ref"].Tag()],
                  "matrix": d["mat"].T.flatten().tolist(),  # column-major
                  "extras": {"label": label, "group": d["group"],
                             "explode": round(off[d["group"]], 3)}})
    children.append(len(nodes) - 1)

# root: translate axis to origin, then rotate -90 deg about Y (STEP +Z -> -X)
T = np.eye(4); T[:3, 3] = (-cx, -cy, -cz)
R = np.array([[0, 0, -1, 0], [0, 1, 0, 0], [1, 0, 0, 0], [0, 0, 0, 1]], dtype=float)
nodes[0] = {"name": "BiPathCPG actuator", "children": children,
            "matrix": (R @ T).T.flatten().tolist(),
            "extras": {"units": "mm", "axis": "local Z"}}

gltf = {"asset": {"version": "2.0", "generator": "BiPathCPG STEP->GLB (OCCT)"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": nodes,
        "meshes": gl_meshes, "materials": materials,
        "accessors": accessors, "bufferViews": buffer_views,
        "buffers": [{"byteLength": sum(len(c) for c in bin_chunks)}]}

js = json.dumps(gltf, separators=(",", ":")).encode()
js += b" " * ((-len(js)) % 4)
binb = b"".join(bin_chunks)
total = 12 + 8 + len(js) + 8 + len(binb)
with open(OUT, "wb") as fh:
    fh.write(struct.pack("<III", 0x46546C67, 2, total))
    fh.write(struct.pack("<II", len(js), 0x4E4F534A)); fh.write(js)
    fh.write(struct.pack("<II", len(binb), 0x004E4942)); fh.write(binb)
print(f"wrote {OUT}: {total/1e6:.2f} MB, {len(gl_meshes)} meshes, {len(inst)} instances, "
      f"{tri_total} unique triangles")
