"""Helpers for model scripts (runs inside Blender). Available in scripts as `k`.

Everything builds with applied transforms (no stray scale/rotation), metric units, Z up in
Blender (exported Y up to glTF), and UVs on every primitive.

    k.mat("icing_white")  # or k.mat("roof", color="gingerbread"): names from style 3d.palette (PALETTE_NAMES)
    k.mat("wood", "#ab5236", roughness=0.8)          # raw hex also works; palette index is deprecated
    crate = k.box("crate", (1, 1, 1), bevel=0.03, material=wood)   # sits on the ground (z=0)
    post  = k.cylinder("post", radius=0.05, depth=1.2, location=(0.4, 0, 0), material=metal)
    k.sphere("ball", radius=0.3); k.smooth(post, angle=40)   # style 3d.* gives segment/shading defaults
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
PALETTE_NAMES: dict[str, str] = {}  # style 3d.palette {name: hex}; empty when the style has none
LEGACY: list[str] = []              # by-index color uses (deprecation note, only with named palette)
_cur: tuple | None = None  # (part name, session_uids of objects that existed before it)


def resolve_color(c, names: dict | None = None, palette: list | None = None,
                  legacy: list | None = None) -> str:
    """Color spec -> '#rrggbb'. Spec: palette name, '#hex', or (deprecated) palette index."""
    names = PALETTE_NAMES if names is None else names
    palette = PALETTE if palette is None else palette
    legacy = LEGACY if legacy is None else legacy
    if isinstance(c, bool) or not isinstance(c, (int, str)):
        raise ValueError(f"color must be a palette name, '#rrggbb' or index, got {c!r}")
    if isinstance(c, int):
        if names:
            note = "color given by palette index; use the 3d palette names instead"
            if note not in legacy:
                legacy.append(note)
        if not palette:
            raise ValueError("no palette defined in the style; use '#rrggbb'")
        return palette[c % len(palette)]
    if c in names:
        return names[c]
    t = c.lstrip("#")
    if (c.startswith("#") or not names) and len(t) == 6 and all(x in "0123456789abcdefABCDEF" for x in t):
        return "#" + t
    if names:
        raise ValueError(f"unknown color {c!r}; available palette names: {', '.join(names)}")
    raise ValueError(f"unknown color {c!r}; this style has no named 3d palette, use '#rrggbb'")


def _hex(c) -> tuple[float, float, float, float]:
    c = resolve_color(c).lstrip("#")
    srgb = [int(c[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in srgb]
    return (*lin, 1.0)


def mat(name: str, color=None, roughness: float = 0.7, metallic: float = 0.0,
        emission=None, emission_strength: float = 0.0):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except AttributeError:
        pass
    bsdf = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        bsdf = m.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
    if color is None:  # no color: a palette name equal to the material name, else the old grey
        color = name if name in PALETTE_NAMES else "#c2c3c7"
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


# ---- style-driven defaults (STYLE = the active style's 3d section; missing keys = old behavior) ----

def style_segments(kind: str, default: int = 12, style: dict | None = None) -> int:
    """Default side count for a round shape ('cylinder', 'cone', 'sphere', 'torus')."""
    seg = ((STYLE if style is None else style).get("segments")) or {}
    v = seg.get(kind, seg.get("cylinder") if kind == "torus" else None)
    return max(3, int(v)) if v else default


def style_bevel_segments(default: int = 1, style: dict | None = None) -> int:
    v = (((STYLE if style is None else style).get("bevel")) or {}).get("segments")
    return max(1, int(v)) if v else default


def style_shading(style: dict | None = None) -> tuple[str, float]:
    """(mode flat|smooth|auto, angle limit in degrees)."""
    sh = (STYLE if style is None else style).get("shading") or {}
    return sh.get("mode", "flat"), float(sh.get("angle_limit_deg", 30))


def smooth(ob, angle: float | None = None):
    """Smooth shading with an angle limit (degrees; default = style 3d.shading.angle_limit_deg).
    Faces smooth; edges sharper than the angle (or open) stay sharp."""
    ang = math.radians(style_shading()[1] if angle is None else angle)
    me = ob.data
    bm = bmesh.new()
    bm.from_mesh(me)
    for f in bm.faces:
        f.smooth = True
    for e in bm.edges:
        e.smooth = not (len(e.link_faces) == 2 and e.calc_face_angle(0.0) > ang)
    bm.to_mesh(me)
    bm.free()
    me.update()
    return ob


# ---- pure geometry helpers for model_check (boxes are (lo, hi) xyz tuples; no bpy needed) ----------

def bbox_gap(a, b) -> float:
    """Distance between two boxes; 0 when they touch or overlap."""
    return math.sqrt(sum(max(0.0, a[0][i] - b[1][i], b[0][i] - a[1][i]) ** 2 for i in range(3)))


def disconnected(boxes: dict, tol: float) -> list[list[str]]:
    """Groups of names whose boxes don't touch (within tol) the main group (the one with the most
    objects, then the biggest extent)."""
    names = list(boxes)
    par = {n: n for n in names}

    def root(n):
        while par[n] != n:
            par[n] = par[par[n]]
            n = par[n]
        return n

    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if bbox_gap(boxes[a], boxes[b]) <= tol:
                par[root(a)] = root(b)
    groups: dict[str, list[str]] = {}
    for n in names:
        groups.setdefault(root(n), []).append(n)

    def weight(g):
        lo = [min(boxes[n][0][i] for n in g) for i in range(3)]
        hi = [max(boxes[n][1][i] for n in g) for i in range(3)]
        return len(g), math.prod(h - l for l, h in zip(lo, hi))

    gs = sorted(groups.values(), key=weight, reverse=True)
    return [sorted(g) for g in gs[1:]]


def overhangs(base: tuple, boxes: dict, tol: float) -> list[tuple[str, str, float]]:
    """(name, side, amount) for each box sticking out of the base's XY footprint by more than tol."""
    out = []
    for n, (lo, hi) in boxes.items():
        for i, ax in enumerate("xy"):
            if base[0][i] - lo[i] > tol:
                out.append((n, "-" + ax, base[0][i] - lo[i]))
            if hi[i] - base[1][i] > tol:
                out.append((n, "+" + ax, hi[i] - base[1][i]))
    return out


def size_mismatch(dims, want, tol: float) -> list[str]:
    """Compare w,d,h (x,y,z metres) with the requested size; one short line per axis off by > tol."""
    return [f"{ax} {d:.3f} m vs requested {w:.3f} m" for ax, d, w in zip("wdh", dims, want)
            if w is not None and abs(d - w) > tol]


def round_issues(name: str, kind: str, seg: int, faces: int, smooth_faces: int, style: dict) -> list[str]:
    """Round shapes that flat-shade or have fewer sides than the style's 3d.segments/shading ask for."""
    out = []
    mode = style_shading(style)[0]
    if mode in ("smooth", "auto") and faces and smooth_faces < faces / 2:
        out.append(f"{name}: {kind} is flat shaded (style shading {mode})")
    want = (style.get("segments") or {}).get(kind) or (
        (style.get("segments") or {}).get("cylinder") if kind == "torus" else None)
    if want and seg < int(want):
        out.append(f"{name}: {kind} has {seg} segments, style wants {want}")
    return out


def flat(ob):
    for p in ob.data.polygons:
        p.use_smooth = False
    return ob


def _round(ob, kind: str, seg: int):
    """Tag a round shape so model_check can compare it with the style (kind, side count)."""
    ob["kiln_round"] = kind
    ob["kiln_seg"] = int(seg)
    return ob


def _auto_shade(ob, round_shape: bool):
    """Apply the style's shading: smooth = every shape, auto = round shapes only, flat = none."""
    mode = style_shading()[0]
    if mode == "smooth" or (mode == "auto" and round_shape):
        smooth(ob)
    return ob


def box(name: str, size=(1, 1, 1), location=(0, 0, 0), bevel: float = 0.0,
        bevel_segments: int | None = None, material=None, on_ground: bool = True):
    """Box of `size` meters. on_ground: bottom at the object's origin (z = location.z).
    bevel_segments default: style 3d.bevel.segments."""
    bm = bmesh.new()
    _uv(bm)
    bmesh.ops.create_cube(bm, size=1.0, calc_uvs=True)
    sx, sy, sz = size
    for v in bm.verts:
        v.co = Vector((v.co.x * sx, v.co.y * sy, v.co.z * sz + (sz / 2 if on_ground else 0)))
    ob = _object(name, bm, material, location)
    if bevel > 0:
        add_bevel(ob, bevel, bevel_segments)
    return _auto_shade(ob, False)


def cylinder(name: str, radius: float = 0.5, depth: float = 1.0, vertices: int | None = None,
             location=(0, 0, 0), axis: str = "Z", material=None, on_ground: bool = True,
             radius_top: float | None = None, _kind: str = "cylinder"):
    """vertices default: style 3d.segments.cylinder (12 if unset)."""
    vertices = vertices or style_segments(_kind)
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
    return _auto_shade(_round(_object(name, bm, material, location), _kind, vertices), True)


def cone(name: str, radius: float = 0.5, depth: float = 1.0, vertices: int | None = None,
         location=(0, 0, 0), axis: str = "Z", material=None, on_ground: bool = True):
    """Cone (point up). vertices default: style 3d.segments.cone."""
    return cylinder(name, radius, depth, vertices, location, axis, material, on_ground,
                    radius_top=0.0, _kind="cone")


def sphere(name: str, radius: float = 0.5, segments: int | None = None, rings: int | None = None,
           location=(0, 0, 0), material=None, on_ground: bool = True):
    """UV sphere. segments default: style 3d.segments.sphere; rings default segments // 2.
    on_ground: bottom touches the origin plane."""
    segments = segments or style_segments("sphere")
    rings = rings or max(2, segments // 2)
    bm = bmesh.new()
    _uv(bm)
    bmesh.ops.create_uvsphere(bm, u_segments=segments, v_segments=rings, radius=radius,
                              calc_uvs=True)
    if on_ground:
        bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, radius))
    return _auto_shade(_round(_object(name, bm, material, location), "sphere", segments), True)


def torus(name: str, major: float = 0.5, minor: float = 0.15, segments: int | None = None,
          ring_segments: int | None = None, location=(0, 0, 0), material=None,
          on_ground: bool = True):
    """Torus in the XY plane. segments (around) default: style 3d.segments.torus, else cylinder;
    ring_segments (tube) default segments // 2, min 3."""
    n = segments or style_segments("torus")
    m = ring_segments or max(3, n // 2)
    z0 = minor if on_ground else 0.0
    bm = bmesh.new()
    uv = _uv(bm)

    def pt(i, j):
        r = major + minor * math.cos(2 * math.pi * j / m)
        a = 2 * math.pi * i / n
        return (r * math.cos(a), r * math.sin(a), minor * math.sin(2 * math.pi * j / m) + z0)

    vs = [[bm.verts.new(pt(i, j)) for j in range(m)] for i in range(n)]
    for i in range(n):
        for j in range(m):
            f = bm.faces.new((vs[i][j], vs[(i + 1) % n][j], vs[(i + 1) % n][(j + 1) % m],
                              vs[i][(j + 1) % m]))
            for loop, (u, v) in zip(f.loops, ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1))):
                loop[uv].uv = (u / n, v / m)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return _auto_shade(_object(name, bm, material, location), True)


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


def add_bevel(ob, width: float = 0.02, segments: int | None = None, angle_deg: float = 30):
    m = ob.modifiers.new("Bevel", "BEVEL")
    m.width = width
    m.segments = segments or style_bevel_segments()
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
