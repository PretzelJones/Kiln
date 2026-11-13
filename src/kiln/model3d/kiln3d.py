"""Helpers for model scripts (runs inside Blender). Available in scripts as `k`.

Everything builds with applied transforms (no stray scale/rotation), metric units, Z up in
Blender (exported Y up to glTF), and UVs on every primitive.

    k.mat("wood", "#ab5236", roughness=0.8)          # or k.mat("wood", 4) = palette index
    crate = k.box("crate", (1, 1, 1), bevel=0.03, material=wood)   # sits on the ground (z=0)
    post  = k.cylinder("post", radius=0.05, depth=1.2, location=(0.4, 0, 0), material=metal)
    k.parent(post, crate); k.join([a, b], "body"); k.origin_bottom(obj)
"""

from __future__ import annotations

import math
from contextlib import contextmanager

import bmesh
import bpy
from mathutils import Matrix, Vector

PALETTE: list[str] = []
STYLE: dict = {}
_cur: tuple | None = None  # (part name, session_uids of objects that existed before it)


def _hex(c) -> tuple[float, float, float, float]:
    if isinstance(c, int):
        c = PALETTE[c % len(PALETTE)]
    c = c.lstrip("#")
    srgb = [int(c[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in srgb]
    return (*lin, 1.0)


def mat(name: str, color="#c2c3c7", roughness: float = 0.7, metallic: float = 0.0,
        emission=None, emission_strength: float = 0.0):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except AttributeError:
        pass
    bsdf = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        bsdf = m.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
    col = _hex(color)
    bsdf.inputs["Base Color"].default_value = col
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Metallic"].default_value = metallic
    if emission is not None:
        for key in ("Emission Color", "Emission"):
            if key in bsdf.inputs:
                bsdf.inputs[key].default_value = _hex(emission)
                break
        if "Emission Strength" in bsdf.inputs:
            bsdf.inputs["Emission Strength"].default_value = emission_strength
    m.diffuse_color = col  # Workbench 'MATERIAL' color
    return m


def _object(name: str, bm, material=None, location=(0, 0, 0), collection=None):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    (collection or bpy.context.scene.collection).objects.link(ob)
    ob.location = Vector(location)
    if material is not None:
        me.materials.append(material)
    return ob


def _uv(bm):
    return bm.loops.layers.uv.verify()


def box(name: str, size=(1, 1, 1), location=(0, 0, 0), bevel: float = 0.0,
        bevel_segments: int = 1, material=None, on_ground: bool = True):
    """Box of `size` meters. on_ground: bottom at the object's origin (z = location.z)."""
    bm = bmesh.new()
    _uv(bm)
    bmesh.ops.create_cube(bm, size=1.0, calc_uvs=True)
    sx, sy, sz = size
    for v in bm.verts:
        v.co = Vector((v.co.x * sx, v.co.y * sy, v.co.z * sz + (sz / 2 if on_ground else 0)))
    ob = _object(name, bm, material, location)
    if bevel > 0:
        add_bevel(ob, bevel, bevel_segments)
    return ob


def cylinder(name: str, radius: float = 0.5, depth: float = 1.0, vertices: int = 12,
             location=(0, 0, 0), axis: str = "Z", material=None, on_ground: bool = True,
             radius_top: float | None = None):
    bm = bmesh.new()
    _uv(bm)
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=vertices,
                          radius1=radius, radius2=radius if radius_top is None else radius_top,
                          depth=depth, calc_uvs=True)
    if on_ground and axis == "Z":
        bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, depth / 2))
    if axis in ("X", "Y"):
        rot = Matrix.Rotation(math.pi / 2, 4, "Y" if axis == "X" else "X")
        bmesh.ops.transform(bm, matrix=rot, verts=bm.verts)
    return _object(name, bm, material, location)


def wedge(name: str, size=(1, 1, 1), location=(0, 0, 0), material=None):
    """Triangular prism (ramp): full height at -Y, zero at +Y."""
    sx, sy, sz = size
    bm = bmesh.new()
    _uv(bm)
    pts = [(-sx / 2, -sy / 2, 0), (sx / 2, -sy / 2, 0), (sx / 2, sy / 2, 0), (-sx / 2, sy / 2, 0),
           (-sx / 2, -sy / 2, sz), (sx / 2, -sy / 2, sz)]
    v = [bm.verts.new(p) for p in pts]
    for f in ((0, 3, 2, 1), (0, 1, 5, 4), (1, 2, 5), (0, 4, 3), (3, 4, 5, 2)):
        bm.faces.new([v[i] for i in f])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    ob = _object(name, bm, material, location)
    box_uv(ob)
    return ob


def add_bevel(ob, width: float = 0.02, segments: int = 1, angle_deg: float = 30):
    m = ob.modifiers.new("Bevel", "BEVEL")
    m.width = width
    m.segments = segments
    m.limit_method = "ANGLE"
    m.angle_limit = math.radians(angle_deg)
    m.harden_normals = False
    return m


def box_uv(ob, size: float = 1.0):
    """Cube projection UVs (good for wood/stone textures)."""
    me = ob.data
    bm = bmesh.new()
    bm.from_mesh(me)
    uv = _uv(bm)
    for f in bm.faces:
        n = f.normal
        ax = max(range(3), key=lambda i: abs(n[i]))
        for loop in f.loops:
            co = loop.vert.co
            u, w = [(co.y, co.z), (co.x, co.z), (co.x, co.y)][ax]
            loop[uv].uv = (u / size + 0.5, w / size + 0.5)  # centered objects land in 0..1
    bm.to_mesh(me)
    bm.free()


def parent(child, parent_ob):
    mw = child.matrix_world.copy()
    child.parent = parent_ob
    child.matrix_world = mw


def join(objs, name: str):
    objs = list(objs)
    for o in objs:
        for m in list(o.modifiers):
            _apply_modifier(o, m)
    ctx = {"active_object": objs[0], "selected_editable_objects": objs, "selected_objects": objs}
    with bpy.context.temp_override(**ctx):
        bpy.ops.object.join()
    objs[0].name = name
    objs[0].data.name = name
    return objs[0]


def _apply_modifier(o, m):
    with bpy.context.temp_override(object=o, active_object=o):
        bpy.ops.object.modifier_apply(modifier=m.name)


def origin_bottom(ob):
    """Move the origin to the bottom-center of the object's geometry (keeps world position)."""
    me = ob.data
    xs = [v.co.x for v in me.vertices]
    ys = [v.co.y for v in me.vertices]
    zs = [v.co.z for v in me.vertices]
    off = Vector(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, min(zs)))
    me.transform(Matrix.Translation(-off))
    ob.location = ob.location + ob.matrix_world.to_3x3() @ off


def origin_at(ob, point):
    """Move the origin to a world-space point (e.g. a hinge) without moving the geometry."""
    p = Vector(point)
    local = ob.matrix_world.inverted() @ p
    ob.data.transform(Matrix.Translation(-local))
    ob.location = p


def image_material(name: str, image_path: str, roughness: float = 0.8, pixelated: bool = True):
    """Material using an image (e.g. an image-module asset's PNG) as base color."""
    m = mat(name, "#ffffff", roughness)
    nt = m.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.load(image_path, check_existing=True)
    tex.interpolation = "Closest" if pixelated else "Linear"
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    return m


# ---- parts: model specs hold named script sections; each runs inside part("name") --------------

def begin_part(name: str) -> None:
    """Start a part: objects created until end_part() get the custom property kiln_part=name."""
    global _cur
    if _cur is not None:
        raise RuntimeError(f"part {name!r} started inside part {_cur[0]!r}")
    _cur = (name, {o.session_uid for o in bpy.data.objects})


def end_part() -> None:
    global _cur
    if _cur is None:
        return
    name, before = _cur
    _cur = None
    for o in bpy.data.objects:
        if o.session_uid not in before:
            o["kiln_part"] = name


def current_part() -> str | None:
    return _cur[0] if _cur else None


@contextmanager
def part(name: str):
    begin_part(name)
    yield
    end_part()
