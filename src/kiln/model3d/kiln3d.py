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
    """emission: color, or (color, strength); a plain color uses emission_strength."""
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
        if isinstance(emission, (tuple, list)):
            _need(len(emission) == 2, "emission must be a color or (color, strength)")
            emission, emission_strength = emission[0], float(emission[1])
        for key in ("Emission Color", "Emission"):
            if key in bsdf.inputs:
                bsdf.inputs[key].default_value = _hex(emission)
                break
        if "Emission Strength" in bsdf.inputs:
            bsdf.inputs["Emission Strength"].default_value = emission_strength
    m.diffuse_color = col  # Workbench 'MATERIAL' color
    return m


def set_alpha(m, alpha: float):
    """Principled alpha + blended render/blend mode (glTF exports alphaMode BLEND)."""
    bsdf = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Alpha"].default_value = alpha
    if hasattr(m, "surface_render_method"):
        m.surface_render_method = "BLENDED"
    if hasattr(m, "blend_method"):
        try:
            m.blend_method = "BLEND"
        except (TypeError, AttributeError):
            pass
    d = tuple(m.diffuse_color)
    m.diffuse_color = (d[0], d[1], d[2], alpha)


def material_alpha(m) -> float:
    """Constant Principled alpha of a material (1.0 when opaque, linked or without nodes)."""
    nt = getattr(m, "node_tree", None)
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None) if nt else None
    if bsdf is None or bsdf.inputs["Alpha"].is_linked:
        return 1.0
    return float(bsdf.inputs["Alpha"].default_value)


def glass(name: str, color=None, alpha: float = 0.3, roughness: float = 0.05):
    """Transparent material: alpha 0..1 (exports as glTF alphaMode BLEND; USDZ keeps opacity)."""
    _need(0.0 <= alpha <= 1.0, "alpha must be 0..1")
    m = mat(name, color, roughness)
    set_alpha(m, alpha)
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
    """Triangular prism: base on z=0 (origin at base center), ridge along X at -Y (full height sz),
    sloping down to zero at +Y; triangle ends at +-X. Each face gets its own UV island."""
    sx, sy, sz = size
    bm = bmesh.new()
    uv = _uv(bm)
    pts = [(-sx / 2, -sy / 2, 0), (sx / 2, -sy / 2, 0), (sx / 2, sy / 2, 0), (-sx / 2, sy / 2, 0),
           (-sx / 2, -sy / 2, sz), (sx / 2, -sy / 2, sz)]
    v = [bm.verts.new(p) for p in pts]
    faces = [bm.faces.new([v[i] for i in f])
             for f in ((0, 3, 2, 1), (0, 1, 5, 4), (1, 2, 5), (0, 4, 3), (3, 4, 5, 2))]
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    for n, f in enumerate(faces):  # 3x2 atlas, one cell per face, uniform scale inside the cell
        n_ = f.normal
        e1 = (f.verts[1].co - f.verts[0].co).normalized()
        e2 = n_.cross(e1).normalized()
        pr = [(l.vert.co.dot(e1), l.vert.co.dot(e2)) for l in f.loops]
        x0, y0 = min(p[0] for p in pr), min(p[1] for p in pr)
        w = max(max(p[0] for p in pr) - x0, 1e-9)
        h = max(max(p[1] for p in pr) - y0, 1e-9)
        cell, m = 1 / 3, 0.02
        sc = (cell - 2 * m) / max(w, h)
        ox, oy = (n % 3) * cell + m, (n // 3) * 0.5 + m
        for l, (px, py) in zip(f.loops, pr):
            l[uv].uv = (ox + (px - x0) * sc, oy + (py - y0) * sc)
    return _object(name, bm, material, location)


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


# ---- shape helpers (style neutral: explicit params; segments/bevel/shading default from style) ----

def _m(material):
    """Material object, or a palette/material name."""
    return mat(material) if isinstance(material, str) else material


def _need(cond: bool, msg: str):
    if not cond:
        raise ValueError(msg)


def _pts2(pts, what: str = "outline") -> list[tuple[float, float]]:
    _need(len(pts) >= 3, f"{what} needs at least 3 points")
    return [(float(p[0]), float(p[1])) for p in pts]


def _outline_points(outline, curve_segments: int) -> list[tuple[float, float]]:
    """(x, y) = corner; (cx, cy, x, y) = quadratic curve to (x, y) with control (cx, cy)."""
    _need(len(outline) >= 3, "outline needs at least 3 points")
    pts: list[tuple[float, float]] = []
    for p in outline:
        _need(len(p) in (2, 4), "outline items are (x, y) or (cx, cy, x, y)")
        if len(p) == 2 or not pts:
            pts.append((float(p[-2]), float(p[-1])))
            continue
        (x0, y0), (cx, cy), (x1, y1) = pts[-1], p[:2], p[2:]
        for i in range(1, curve_segments + 1):
            t = i / curve_segments
            pts.append(((1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x1,
                        (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y1))
    return pts


def extrude_outline(name: str, outline, depth: float = 0.1, bevel: float = 0.0,
                    bevel_segments: int | None = None, curve_segments: int | None = None,
                    plane: str = "XY", location=(0, 0, 0), material=None, on_ground: bool = True):
    """2D outline extruded `depth`. outline items: (x, y) corner or (cx, cy, x, y) quadratic curve
    to (x, y). plane XY: extruded up Z (bottom at z=0 if on_ground); plane XZ: a wall-style plate
    facing -Y, thickness centered on y=0, outline y = height (bottom at z=0 if on_ground)."""
    _need(depth > 0, "depth must be > 0")
    _need(plane in ("XY", "XZ"), "plane is 'XY' or 'XZ'")
    cs = curve_segments or max(2, style_segments("cylinder") // 3)
    pts = _outline_points(outline, cs)
    if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1])) < 0:
        pts.reverse()  # counter-clockwise
    n = len(pts)
    bm = bmesh.new()
    _uv(bm)
    lo = [bm.verts.new((x, y, 0.0)) for x, y in pts]
    hi = [bm.verts.new((x, y, depth)) for x, y in pts]
    bm.faces.new(lo[::-1])
    bm.faces.new(hi)
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((lo[i], lo[j], hi[j], hi[i]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if plane == "XZ":  # outline (x, y) -> (x, z); depth along +y, then centered; front = -Y
        ymin = min(p[1] for p in pts)
        m = Matrix.Rotation(math.pi / 2, 4, "X") @ Matrix.Translation((0, 0, -depth / 2))
        bmesh.ops.transform(bm, matrix=m, verts=bm.verts)
        bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, -ymin if on_ground else 0))
    ob = _object(name, bm, _m(material), location)
    box_uv(ob, max(1e-6, max(max(abs(p[0]), abs(p[1])) for p in pts) * 2))
    if bevel > 0:
        add_bevel(ob, bevel, bevel_segments)
    return _auto_shade(ob, False)


def lathe(name: str, profile, segments: int | None = None, location=(0, 0, 0), material=None,
          on_ground: bool = True, closed: bool = True):
    """Revolve a profile [(radius, z), ...] about Z. closed: radius>0 end points get flat caps.
    Radius 0 points are poles. segments default style 3d.segments.cylinder."""
    _need(len(profile) >= 2, "profile needs at least 2 points")
    _need(all(p[0] >= 0 for p in profile), "profile radii must be >= 0")
    seg = segments or style_segments("cylinder")
    _need(seg >= 3, "segments must be >= 3")
    prof = [(float(r), float(z)) for r, z in profile]
    if on_ground:
        z0 = min(z for _, z in prof)
        prof = [(r, z - z0) for r, z in prof]
    if closed:  # add axis points so open ends are capped
        if prof[0][0] > 0:
            prof.insert(0, (0.0, prof[0][1]))
        if prof[-1][0] > 0:
            prof.append((0.0, prof[-1][1]))
    bm = bmesh.new()
    uv = _uv(bm)
    rows = []
    for r, z in prof:
        if r == 0:
            rows.append([bm.verts.new((0, 0, z))] * seg)
        else:
            rows.append([bm.verts.new((r * math.cos(2 * math.pi * i / seg),
                                       r * math.sin(2 * math.pi * i / seg), z)) for i in range(seg)])
    h = max(1, len(prof) - 1)
    for k_ in range(len(prof) - 1):
        for i in range(seg):
            j = (i + 1) % seg
            vs = [rows[k_][i], rows[k_][j], rows[k_ + 1][j], rows[k_ + 1][i]]
            vs = list(dict.fromkeys(vs))
            if len(vs) < 3:
                continue
            f = bm.faces.new(vs)
            for loop in f.loops:
                loop[uv].uv = (i / seg, k_ / h)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return _auto_shade(_round(_object(name, bm, _m(material), location), "cylinder", seg), True)


def _catmull(pts, sub: int):
    if sub <= 1 or len(pts) < 3:
        return list(pts)
    P = [pts[0]] + list(pts) + [pts[-1]]
    out = []
    for i in range(1, len(P) - 2):
        p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
        for s in range(sub):
            t = s / sub
            out.append(tuple(0.5 * (2 * p1[c] + (-p0[c] + p2[c]) * t
                                    + (2 * p0[c] - 5 * p1[c] + 4 * p2[c] - p3[c]) * t * t
                                    + (-p0[c] + 3 * p1[c] - 3 * p2[c] + p3[c]) * t ** 3)
                             for c in range(3)))
    out.append(tuple(pts[-1]))
    return out


def pipe_along_curve(name: str, points, radius: float = 0.05, segments: int | None = None,
                     subdiv: int = 4, closed: bool = False, location=(0, 0, 0), material=None):
    """Round tube of `radius` swept along 3D `points` (smoothed through them with `subdiv` steps per
    span; subdiv=1 keeps straight segments). closed joins the ends into a loop; otherwise capped.
    Points are in object space (relative to location)."""
    _need(len(points) >= 2, "points needs at least 2 points")
    _need(radius > 0, "radius must be > 0")
    _need(subdiv >= 1, "subdiv must be >= 1")
    seg = segments or style_segments("cylinder")
    _need(seg >= 3, "segments must be >= 3")
    P = [Vector(tuple(map(float, p))) for p in points]
    if closed:
        _need(len(P) >= 3, "closed pipe needs at least 3 points")
        ext = [P[-1]] + P + [P[0], P[1]]
        P = [Vector(c) for c in _catmull([tuple(v) for v in ext], subdiv)]
        P = P[subdiv:subdiv + len(points) * subdiv]
    else:
        P = [Vector(c) for c in _catmull([tuple(v) for v in P], subdiv)]
    n = len(P)
    tans = []
    for i in range(n):
        a, b = P[(i - 1) % n if closed else max(i - 1, 0)], P[(i + 1) % n if closed else min(i + 1, n - 1)]
        tans.append((b - a).normalized())
    ref = Vector((0, 0, 1)) if abs(tans[0].z) < 0.9 else Vector((1, 0, 0))
    nrm = tans[0].cross(ref).normalized()
    bm = bmesh.new()
    _uv(bm)
    rings = []
    for i in range(n):
        if i:  # parallel transport: keep the frame from twisting
            nrm = (nrm - tans[i] * nrm.dot(tans[i])).normalized()
        bin_ = tans[i].cross(nrm)
        rings.append([bm.verts.new(P[i] + radius * (math.cos(2 * math.pi * s / seg) * nrm
                                                    + math.sin(2 * math.pi * s / seg) * bin_))
                      for s in range(seg)])
    for i in range(n if closed else n - 1):
        a, b = rings[i], rings[(i + 1) % n]
        for s in range(seg):
            t = (s + 1) % seg
            bm.faces.new((a[s], a[t], b[t], b[s]))
    if not closed:
        bm.faces.new(rings[0][::-1])
        bm.faces.new(rings[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return _auto_shade(_round(_object(name, bm, _m(material), location), "cylinder", seg), True)


def scallop_edge(name: str, length: float = 1.0, height: float = 0.15, count: int = 6,
                 depth: float = 0.05, thickness: float = 0.03, curve_segments: int | None = None,
                 location=(0, 0, 0), material=None, bevel: float = 0.0):
    """Trim strip (frosting edge, bunting): flat top, bottom edge made of `count` round scallops
    that hang `depth` below a straight band of `height - depth`. Plate in the XZ plane, front -Y,
    centered on x, bottom at z=0."""
    _need(count >= 1, "count must be >= 1")
    _need(length > 0 and thickness > 0, "length and thickness must be > 0")
    _need(0 < depth <= height, "depth must be in (0, height]")
    w = length / count
    cs = curve_segments or max(2, style_segments("cylinder") // 3)
    pts = [(-length / 2, height), (-length / 2, depth)]
    for i in range(count):
        x0 = -length / 2 + i * w
        pts.append((x0 + w / 2, -depth, x0 + w, depth))  # control below -> arc bottoms out at z=0
    pts.append((length / 2, height))
    return extrude_outline(name, pts, thickness, bevel=bevel, curve_segments=cs, plane="XZ",
                           location=location, material=material)


def panel_with_cutouts(name: str, size=(1.0, 0.05, 1.0), cutouts=(), location=(0, 0, 0),
                       material=None, bevel: float = 0.0, on_ground: bool = True):
    """Wall panel (x width, y thickness, z height), front -Y, with holes. cutouts: (x, z, w, h)
    rectangle or (x, z, r) circle, centers relative to the panel center (x) and bottom (z)."""
    sx, sy, sz = size
    _need(min(size) > 0, "size must be positive")
    for c in cutouts:
        _need(len(c) in (3, 4), "cutout is (x, z, w, h) or (x, z, r)")
        _need(all(v > 0 for v in c[2:]), "cutout size must be > 0")
        r = (c[2] / 2, c[3] / 2) if len(c) == 4 else (c[2], c[2])
        _need(abs(c[0]) + r[0] < sx / 2 and 0 < c[1] - r[1] and c[1] + r[1] < sz,
              f"cutout {tuple(c)} must lie inside the panel")
    ob = box(name, size, location, material=material, on_ground=on_ground)
    z0 = sz / 2 if on_ground else 0.0
    for i, c in enumerate(cutouts):
        cz = c[1] - sz / 2 + z0
        if len(c) == 4:
            cut = box(f"{name}_cut{i}", (c[2], sy * 3, c[3]), (c[0], 0, cz), on_ground=False)
        else:
            cut = cylinder(f"{name}_cut{i}", c[2], sy * 3, location=(c[0], 0, cz), axis="Y",
                           on_ground=False)
        bo = ob.modifiers.new("Cut", "BOOLEAN")
        bo.operation, bo.solver, bo.object = "DIFFERENCE", "EXACT", cut
        _apply_modifier(ob, bo)
        bpy.data.objects.remove(cut, do_unlink=True)
    box_uv(ob, max(sx, sz))
    if bevel > 0:
        add_bevel(ob, bevel)
    return _auto_shade(ob, False)


def array_along_path(name: str, source, points, count: int | None = None,
                     spacing: float | None = None, align: bool = True, join_result: bool = False,
                     keep_source: bool = False):
    """Copies of `source` (an object, centered on its origin; +X = forward) placed along a polyline
    `points` (world space, 3D or 2D), evenly `count` times or every `spacing` m. align turns each
    copy about Z to follow the path. Returns the list (or one joined object `name`)."""
    _need(len(points) >= 2, "points needs at least 2 points")
    _need((count is None) != (spacing is None), "give exactly one of count, spacing")
    P = [Vector((*map(float, p[:2]), float(p[2]) if len(p) > 2 else 0.0)) for p in points]
    segs = [(b - a).length for a, b in zip(P, P[1:])]
    total = sum(segs)
    _need(total > 0, "path has zero length")
    if count is None:
        _need(spacing > 0, "spacing must be > 0")
        count = int(total / spacing + 1e-9) + 1
    _need(count >= 1, "count must be >= 1")
    ds = [0.0] if count == 1 else [total * i / (count - 1) for i in range(count)]
    out = []
    for i, d in enumerate(ds):
        k_, acc = 0, 0.0
        while k_ < len(segs) - 1 and acc + segs[k_] < d - 1e-9:
            acc += segs[k_]
            k_ += 1
        t = 0.0 if segs[k_] == 0 else min(1.0, (d - acc) / segs[k_])
        pos = P[k_].lerp(P[k_ + 1], t)
        c = source.copy()
        c.data = source.data.copy()
        c.name = f"{name}_{i}"
        c.data.name = c.name
        for col in source.users_collection:
            col.objects.link(c)
        if align:
            dv = P[k_ + 1] - P[k_]
            c.data.transform(Matrix.Rotation(math.atan2(dv.y, dv.x), 4, "Z"))
        c.location = pos + Vector((0, 0, source.location.z))
        out.append(c)
    if not keep_source:
        bpy.data.objects.remove(source, do_unlink=True)
    return join(out, name) if join_result else out


def layered_stack(name: str, layers, shape: str = "round", segments: int | None = None,
                  location=(0, 0, 0), bevel: float = 0.0, join_result: bool = True):
    """Tiers stacked on Z (cake, tower, totem). layers: [{"size": r (round) or (x, y) (box),
    "height": h, "material": m, "inset": gap below, optional}, ...] bottom first. Returns one object
    `name` (multi-material) or, with join_result=False, the list of layer objects."""
    _need(shape in ("round", "box"), "shape is 'round' or 'box'")
    _need(len(layers) >= 1, "layers needs at least 1 layer")
    for L in layers:
        _need("size" in L and L.get("height", 0) > 0, "each layer needs size and height > 0")
    objs, z = [], 0.0
    for i, L in enumerate(layers):
        z += float(L.get("inset", 0.0))
        sz, h, m = L["size"], float(L["height"]), L.get("material")
        loc = (location[0], location[1], location[2] + z)
        if shape == "round":
            o = cylinder(f"{name}_{i}", float(sz), h, segments, loc, material=_m(m))
        else:
            o = box(f"{name}_{i}", (sz[0], sz[1], h), loc, bevel=bevel, material=_m(m))
        objs.append(o)
        z += h
    if not join_result:
        return objs
    ob = join(objs, name)
    for key in ("kiln_round", "kiln_seg"):
        if key in ob:
            del ob[key]
    return ob
