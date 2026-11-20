"""Kiln job runner. Executed by Blender: blender --background --factory-startup --python runner.py -- job.json

All paths in job.json are relative to the job's directory, so a job folder can be copied to a
remote worker and run there unchanged. Writes out/result.json.
"""

import json
import math
import os
import random
import sys
import time
import traceback

import bmesh
import bpy
from mathutils import Matrix, Vector

JOB_PATH = os.path.abspath(sys.argv[sys.argv.index("--") + 1])
JOB_DIR = os.path.dirname(JOB_PATH)
sys.path.insert(0, JOB_DIR)
import kiln3d as k  # noqa: E402  (copied next to this runner)

JOB = json.load(open(JOB_PATH))
OUT = os.path.join(JOB_DIR, "out")
os.makedirs(OUT, exist_ok=True)
RESULT = {"ok": False, "log": [], "times": {}}


def P(rel):
    return os.path.join(JOB_DIR, rel)


def log(msg):
    RESULT["log"].append(str(msg))


# ---- scene setup -------------------------------------------------------------------------------

def clear_scene():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for coll in (bpy.data.meshes, bpy.data.materials, bpy.data.cameras, bpy.data.lights,
                 bpy.data.images, bpy.data.armatures, bpy.data.actions):
        for item in list(coll):
            coll.remove(item)
    us = bpy.context.scene.unit_settings
    us.system = "METRIC"
    us.scale_length = 1.0
    us.length_unit = "METERS"


def meshes():
    return [o for o in bpy.context.scene.objects if o.type == "MESH"]


def world_bbox(objs=None):
    dg = bpy.context.evaluated_depsgraph_get()
    lo = Vector((1e9, 1e9, 1e9))
    hi = -lo
    for o in objs or meshes():
        ev = o.evaluated_get(dg)
        for c in ev.bound_box:
            w = ev.matrix_world @ Vector(c)
            lo = Vector(map(min, lo, w))
            hi = Vector(map(max, hi, w))
    return lo, hi


def parts_in_scene() -> dict[str, list[str]]:
    """part name -> object names, from the kiln_part property set by kiln3d.part()."""
    out: dict[str, list[str]] = {}
    for o in bpy.data.objects:
        if "kiln_part" in o:
            out.setdefault(str(o["kiln_part"]), []).append(o.name)
    return out


def isolate_parts(names):
    """Preview hook: delete the objects of every part not in `names` (children are kept in place)."""
    keep = set(names)
    drop = [o for o in bpy.data.objects if "kiln_part" in o and o["kiln_part"] not in keep]
    gone = set(drop)
    for o in bpy.data.objects:
        if o not in gone and o.parent in gone:
            mw = o.matrix_world.copy()
            o.parent = None
            o.matrix_world = mw
    for o in drop:
        bpy.data.objects.remove(o, do_unlink=True)


# ---- export / save -----------------------------------------------------------------------------

def save_blend(path):
    if bpy.data.images:
        try:
            bpy.ops.file.pack_all()
        except RuntimeError as e:
            log(f"pack_all: {e}")
    bpy.ops.wm.save_as_mainfile(filepath=path, compress=True)


def export_glb(path, objects=None):
    kw = dict(filepath=path, export_format="GLB", export_yup=JOB.get("up_axis", "Y") == "Y",
              export_apply=True, export_animations=True, export_animation_mode="ACTIONS",
              use_selection=objects is not None)
    if objects is not None:
        for o in bpy.context.scene.objects:
            o.select_set(o in objects)
    while True:
        try:
            bpy.ops.export_scene.gltf(**kw)
            return
        except TypeError as e:  # drop kwargs this Blender version doesn't know
            bad = next((key for key in kw if f'"{key}"' in str(e) or f"'{key}'" in str(e)), None)
            if bad is None or bad == "filepath":
                raise
            log(f"gltf export: dropping unsupported option {bad}")
            kw.pop(bad)


def call_op(op, **kw):
    """Call an exporter operator, dropping options this Blender version doesn't know."""
    while True:
        try:
            return op(**kw)
        except TypeError as e:
            bad = next((key for key in kw if f'"{key}"' in str(e) or f"'{key}'" in str(e)), None)
            if bad is None or bad == "filepath":
                raise
            log(f"export: dropping unsupported option {bad}")
            kw.pop(bad)


def export_fbx(path):
    call_op(bpy.ops.export_scene.fbx, filepath=path, use_selection=False, apply_unit_scale=True,
            apply_scale_options="FBX_SCALE_ALL", axis_forward="-Z", axis_up="Y",
            use_mesh_modifiers=True, add_leaf_bones=False, bake_anim=True,
            bake_anim_use_all_actions=True, bake_anim_use_nla_strips=False, path_mode="COPY",
            embed_textures=True)


def _usdz(path):
    call_op(bpy.ops.wm.usd_export, filepath=path, selected_objects_only=False,
            export_animation=True, export_armatures=True, export_uvmaps=True,
            export_normals=True, export_materials=True, generate_preview_surface=True,
            export_textures=True, overwrite_textures=True, root_prim_path="/root")


def export_usdz(path):
    """USD holds one animation timeline, so a rigged model with several actions gets one file
    per action (<name>_<action>.usdz); the main file carries the first action."""
    arm = next((o for o in bpy.context.scene.objects if o.type == "ARMATURE"), None)
    pref = ["idle", "open", "spin", "walk"]  # the main file carries the most "default" action
    actions = sorted(bpy.data.actions, key=lambda a: (pref.index(a.name) if a.name in pref else 99,
                                                      a.name)) if arm else []
    if not actions:
        _usdz(path)
        RESULT.setdefault("usdz_files", []).append(os.path.basename(path))
        return
    sc = bpy.context.scene
    if arm.animation_data is None:
        arm.animation_data_create()
    stem = path[: -len(".usdz")]
    for i, act in enumerate(actions):
        arm.animation_data.action = act
        try:
            if hasattr(arm.animation_data, "action_slot") and act.slots:
                arm.animation_data.action_slot = act.slots[0]
        except Exception:  # noqa: BLE001
            pass
        f0, f1 = (int(x) for x in act.frame_range)
        sc.frame_start, sc.frame_end = f0, f1
        sc.frame_set(f0)
        targets = [f"{stem}_{k_safe(act.name)}.usdz"] + ([path] if i == 0 else [])
        for t in targets:
            _usdz(t)
            RESULT.setdefault("usdz_files", []).append(os.path.basename(t))
    arm.animation_data.action = None


# ---- checks ------------------------------------------------------------------------------------

def uv_overlap(me, uv_layer, grid=128):
    import numpy as np

    cov = np.zeros((grid, grid), dtype=np.int32)
    out_of_range = 0
    me.calc_loop_triangles()
    uvs = uv_layer.data
    for tri in me.loop_triangles:
        pts = [uvs[li].uv for li in tri.loops]
        if any(not (-1e-4 <= c <= 1 + 1e-4) for p in pts for c in p):
            out_of_range += 1
        (x0, y0), (x1, y1), (x2, y2) = [(p[0] * grid, p[1] * grid) for p in pts]
        minx, maxx = int(max(0, math.floor(min(x0, x1, x2)))), int(min(grid - 1, math.ceil(max(x0, x1, x2))))
        miny, maxy = int(max(0, math.floor(min(y0, y1, y2)))), int(min(grid - 1, math.ceil(max(y0, y1, y2))))
        if maxx < minx or maxy < miny:
            continue
        xs, ys = np.meshgrid(np.arange(minx, maxx + 1) + 0.5, np.arange(miny, maxy + 1) + 0.5)
        d = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(d) < 1e-12:
            continue
        a = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / d
        b = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / d
        inside = (a > 1e-6) & (b > 1e-6) & (1 - a - b > 1e-6)
        cov[miny:maxy + 1, minx:maxx + 1] += inside
    used = int((cov >= 1).sum())
    over = int((cov > 1).sum())
    return (round(100 * over / used, 1) if used else 0.0), out_of_range, round(100 * used / grid ** 2, 1)


def geometry_checks(boxes, tags, dims, opts, issues):
    """Floating parts, overhang past opts.base, size vs opts.size. Returns warnings; size goes to issues."""
    out = []
    tol = max(0.01, 0.01 * max(dims))
    skip = set(opts.get("ignore") or [])
    live = {n: b for n, b in boxes.items() if n not in skip and tags.get(n) not in skip}
    if len(live) > 1:
        for g in k.disconnected(live, tol)[:5]:
            out.append("floating: " + ", ".join(g[:4]) + (f" +{len(g) - 4}" if len(g) > 4 else "")
                       + " not touching the rest")
    base = opts.get("base")
    if base:
        bn = [n for n in boxes if n == base or tags.get(n) == base]
        if not bn:
            out.append(f"base {base!r}: no object or part with that name")
        else:
            fp = ([min(boxes[n][0][i] for n in bn) for i in range(3)],
                  [max(boxes[n][1][i] for n in bn) for i in range(3)])
            over = k.overhangs(fp, {n: b for n, b in boxes.items() if n not in bn}, opts.get("base_tol", 0.01))
            for n, side, amt in over[:8]:
                out.append(f"{n}: overhangs base {base} by {amt:.3f} m ({side})")
    want = opts.get("size")
    if want:
        issues.extend(f"size: {m}" for m in k.size_mismatch(dims, want, opts.get("size_tol", 0.02)))
    return out


def run_check():
    style3d = JOB.get("style3d", {})
    category = JOB.get("category") or "prop"
    budgets = style3d.get("poly_budgets", {})
    budget = JOB["budget"] if "budget" in JOB else budgets.get(category, budgets.get("prop"))
    texel_target = style3d.get("texel_density_px_per_m")
    issues, warnings, objs = [], [], []
    dg = bpy.context.evaluated_depsgraph_get()
    total_tris = 0
    textures = {}
    ms = meshes()
    opts = JOB.get("check_opts") or {}
    boxes, tags = {}, {}
    if not ms:
        return {"ok": False, "issues": ["no mesh objects"], "warnings": [], "tris": 0}
    for o in ms:
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        me.calc_loop_triangles()
        tris = len(me.loop_triangles)
        total_tris += tris
        info = {"name": o.name, "tris": tris, "verts": len(me.vertices), "faces": len(me.polygons),
                "smooth_faces": sum(1 for q in me.polygons if q.use_smooth), "materials": [m.name for m in o.data.materials if m]}
        bb = [ev.matrix_world @ Vector(c) for c in ev.bound_box]
        boxes[o.name] = (tuple(min(v[i] for v in bb) for i in range(3)), tuple(max(v[i] for v in bb) for i in range(3)))
        tags[o.name] = str(o["kiln_part"]) if "kiln_part" in o else None
        if "kiln_round" in o:
            warnings.extend(k.round_issues(o.name, str(o["kiln_round"]), int(o.get("kiln_seg", 0)),
                                           info["faces"], info["smooth_faces"], style3d))
        rot = o.rotation_euler if o.rotation_mode != "QUATERNION" else o.rotation_quaternion.to_euler()
        if any(abs(s - 1) > 1e-4 for s in o.scale):
            (issues if any(s < 0 for s in o.scale) else warnings).append(
                f"{o.name}: unapplied scale {tuple(round(s, 3) for s in o.scale)}")
        if any(abs(r) > 1e-4 for r in rot) and o.parent is None:
            warnings.append(f"{o.name}: unapplied rotation "
                            f"{tuple(round(math.degrees(r), 1) for r in rot)} deg")
        bm = bmesh.new()
        bm.from_mesh(me)
        boundary = sum(1 for e in bm.edges if e.is_boundary)
        nonman = sum(1 for e in bm.edges if not e.is_manifold and not e.is_boundary)
        nonman_v = sum(1 for v in bm.verts if not v.is_manifold)
        info.update(boundary_edges=boundary, non_manifold_edges=nonman, non_manifold_verts=nonman_v)
        if nonman:
            issues.append(f"{o.name}: {nonman} non-manifold edges")
        if boundary:
            warnings.append(f"{o.name}: {boundary} open boundary edges (holes or open shell)")
        before = [f.normal.copy() for f in bm.faces]
        bm2 = bm.copy()
        bmesh.ops.recalc_face_normals(bm2, faces=bm2.faces)
        flipped = sum(1 for f, n in zip(bm2.faces, before) if f.normal.dot(n) < 0)
        if not boundary and len(bm.faces):
            vol = bm.calc_volume(signed=True)
            info["volume_m3"] = round(vol, 5)
            if vol < 0:
                issues.append(f"{o.name}: normals point inward (negative volume)")
        if flipped:
            issues.append(f"{o.name}: {flipped} faces with flipped normals")
        info["flipped_faces"] = flipped
        bm2.free()
        bm.free()
        uvl = me.uv_layers.active
        if uvl is None:
            issues.append(f"{o.name}: no UV map")
        else:
            ov, oor, cov = uv_overlap(me, uvl)
            info.update(uv_overlap_pct=ov, uv_out_of_range_tris=oor, uv_coverage_pct=cov)
            if ov > 1.0:
                warnings.append(f"{o.name}: {ov}% of used UV area overlaps (fine for tiling "
                                "textures, bad for baking)")
            if oor:
                warnings.append(f"{o.name}: {oor} triangles outside 0..1 UV space")
        # texel density for image textures on this object
        for m in o.data.materials:
            if not m or not m.node_tree:
                continue
            for n in m.node_tree.nodes:
                if n.type == "TEX_IMAGE" and n.image:
                    w, h = n.image.size
                    textures[n.image.name] = {"size": [w, h], "pot": (w & (w - 1) == 0)
                                              and (h & (h - 1) == 0), "material": m.name}
                    if uvl is not None and w and h:
                        world_area = sum(t.area for t in me.loop_triangles) or 1e-9
                        uv_area = 0.0
                        for t in me.loop_triangles:
                            a, b, c = [uvl.data[li].uv for li in t.loops]
                            uv_area += abs((b - a).cross(c - a)) / 2
                        info["texel_density_px_per_m"] = round(math.sqrt(uv_area * w * h / world_area), 1)
        ev.to_mesh_clear()
        objs.append(info)
    for name, t in textures.items():
        if not t["pot"]:
            warnings.append(f"texture {name} is {t['size'][0]}x{t['size'][1]}, not a power of two")
        if max(t["size"]) > 2048:
            warnings.append(f"texture {name} is larger than 2048 px")
    if texel_target:
        for info in objs:
            td = info.get("texel_density_px_per_m")
            if td and not (0.5 * texel_target <= td <= 2 * texel_target):
                warnings.append(f"{info['name']}: texel density {td} px/m vs style {texel_target}")
    lo, hi = world_bbox()
    dims = [round(hi[i] - lo[i], 4) for i in range(3)]
    ranges = {"prop_small": (0.03, 1.0), "prop": (0.15, 4.0), "character": (0.4, 4.0),
              "vehicle": (0.8, 20.0), "environment": (0.5, 500.0)}
    rng = ranges.get(category, (0.01, 100.0))
    if not rng[0] <= max(dims) <= rng[1]:
        warnings.append(f"largest dimension {max(dims)} m is unusual for a {category} "
                        f"(expected {rng[0]}-{rng[1]} m)")
    roots = [o for o in bpy.context.scene.objects if o.parent is None and o.type in ("MESH", "ARMATURE", "EMPTY")]
    origin = None
    if len(roots) == 1:
        r = roots[0]
        want = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
        off = r.matrix_world.translation - want
        origin = {"root": r.name, "offset_from_bottom_center_m": [round(c, 4) for c in off]}
        if off.length > max(0.01, 0.02 * max(dims)):
            warnings.append(f"origin of {r.name} is {off.length:.3f} m from the bottom-center "
                            "(engines expect props to sit on their origin)")
    else:
        warnings.append(f"{len(roots)} root objects; parent them to one root so the asset moves "
                        "as one")
    warnings.extend(geometry_checks(boxes, tags, dims, opts, issues))
    warnings.extend(f"deprecated: {n}" for n in k.LEGACY)
    if bpy.context.scene.unit_settings.scale_length != 1.0:
        issues.append("scene unit scale is not 1.0")
    if budget is not None and total_tris > budget:
        issues.append(f"{total_tris} triangles exceeds the {category} budget of {budget}")
    return {"ok": not issues, "issues": issues, "warnings": warnings, "tris": total_tris,
            "budget": budget, "category": category, "tier": JOB.get("tier", "simple"), "dimensions_m": dims,
            "up_axis": {"blender": "Z", "export": JOB.get("up_axis", "Y")}, "origin": origin,
            "objects": objs, "textures": textures,
            "actions": [a.name for a in bpy.data.actions]}


# ---- rendering ---------------------------------------------------------------------------------

def setup_gpu():
    info = {"cycles_device": "CPU"}
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for dt in ("METAL", "OPTIX", "CUDA", "HIP", "ONEAPI"):
            try:
                prefs.compute_device_type = dt
            except TypeError:
                continue
            prefs.get_devices()
            devs = [d for d in prefs.devices if d.type == dt]
            if devs:
                for d in prefs.devices:
                    d.use = d.type == dt
                info = {"cycles_device": f"GPU ({dt}: {devs[0].name})"}
                break
    except Exception as e:  # noqa: BLE001
        info["cycles_error"] = str(e)
    return info


def make_camera(center, radius, az_deg, el_deg, lens=50):
    cam_data = bpy.data.cameras.new("KilnCam")
    cam_data.lens = lens
    cam_data.clip_start = max(0.001, radius * 0.01)
    cam_data.clip_end = radius * 100
    cam = bpy.data.objects.new("KilnCam", cam_data)
    bpy.context.scene.collection.objects.link(cam)
    fov = 2 * math.atan(cam_data.sensor_width / 2 / lens)
    dist = radius / math.sin(fov / 2) * 1.05
    az, el = math.radians(az_deg), math.radians(el_deg)
    if el_deg >= 89:
        cam.location = center + Vector((0, 0, dist))
        cam.rotation_euler = (0, 0, 0)
    else:
        cam.location = center + Vector((dist * math.cos(el) * math.sin(az),
                                        -dist * math.cos(el) * math.cos(az), dist * math.sin(el)))
        direction = center - cam.location
        cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam
    return cam


def setup_lights(center, radius):
    sun_data = bpy.data.lights.new("KilnSun", "SUN")
    sun_data.energy = 3.0
    sun = bpy.data.objects.new("KilnSun", sun_data)
    bpy.context.scene.collection.objects.link(sun)
    sun.rotation_euler = (math.radians(50), 0, math.radians(-35))  # from top-left-front
    fill_data = bpy.data.lights.new("KilnFill", "SUN")
    fill_data.energy = 0.8
    fill = bpy.data.objects.new("KilnFill", fill_data)
    bpy.context.scene.collection.objects.link(fill)
    fill.rotation_euler = (math.radians(65), 0, math.radians(150))
    world = bpy.context.scene.world or bpy.data.worlds.new("KilnWorld")
    bpy.context.scene.world = world
    try:
        world.use_nodes = True
    except AttributeError:
        pass
    bg = next((n for n in world.node_tree.nodes if n.type == "BACKGROUND"), None)
    if bg:
        bg.inputs["Color"].default_value = (0.45, 0.47, 0.5, 1)
        bg.inputs["Strength"].default_value = 0.7
    world.color = (0.45, 0.47, 0.5)
    return [sun, fill]


def configure(engine, size, samples):
    sc = bpy.context.scene
    sc.render.engine = engine
    sc.render.resolution_x = sc.render.resolution_y = size
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    if engine == "CYCLES":
        sc.cycles.samples = samples
        sc.cycles.use_denoising = True
        sc.cycles.device = "GPU" if RESULT.get("device", {}).get("cycles_device", "CPU") != "CPU" else "CPU"
    elif engine == "BLENDER_EEVEE":
        sc.eevee.taa_render_samples = samples
    else:
        sh = sc.display.shading
        sh.light = "STUDIO"
        sh.show_cavity = True
        sh.cavity_type = "BOTH"
        sh.show_object_outline = False


def render_to(path):
    bpy.context.scene.render.filepath = path
    bpy.ops.render.render(write_still=True)


def wire_copies(radius):
    copies = []
    for o in meshes():
        c = o.copy()
        c.data = o.data.copy()
        bpy.context.scene.collection.objects.link(c)
        w = c.modifiers.new("KilnWire", "WIREFRAME")
        w.thickness = radius * 0.008
        w.use_replace = True
        w.use_even_offset = False  # even offset spikes at acute n-gon corners
        c.color = (0.04, 0.05, 0.08, 1)
        o.color = (0.86, 0.86, 0.84, 1)
        copies.append(c)
    return copies


def glass_objects():
    return [o for o in meshes() if any(m and k.material_alpha(m) < 1.0 for m in o.data.materials)]


def set_glass_view(objs, how):
    """Clay/wire views: ghost (object-color alpha 0.25) or hide transparent objects."""
    for o in objs:
        o.hide_render = how == "hide"
        if how == "ghost":
            o.color = (*o.color[:3], 0.25)


VIEWS = [(az, 25) for az in range(0, 360, 45)] + [(0, 90)]


def run_preview():
    p = JOB["preview"]
    size = p.get("size", 256)
    modes = p.get("modes", ["solid", "wireframe", "textured"])
    views = [tuple(v[:2]) for v in p["views"]] if p.get("views") else VIEWS
    if p.get("only_parts"):  # closeup: after check/save/export, so the stored model is untouched
        isolate_parts(p["only_parts"])
    tex_engine = {"eevee": "BLENDER_EEVEE", "cycles": "CYCLES",
                  "workbench": "BLENDER_WORKBENCH"}[p.get("textured_engine", "eevee")]
    lo, hi = world_bbox()
    center = (lo + hi) / 2
    radius = max((hi - lo).length / 2, 0.01)
    lights = setup_lights(center, radius)
    glass_mode = p.get("glass", "ghost")
    glass_objs = glass_objects() if glass_mode != "show" else []
    frames = {}
    times = {}
    for mode in modes:
        t0 = time.time()
        wires = []
        if mode == "solid":
            configure("BLENDER_WORKBENCH", size, 1)
            if glass_objs:  # per-object alpha needs OBJECT color
                for o in meshes():
                    o.color = (0.8, 0.8, 0.78, 1)
                set_glass_view(glass_objs, glass_mode)
                bpy.context.scene.display.shading.color_type = "OBJECT"
            else:
                bpy.context.scene.display.shading.color_type = "SINGLE"
                bpy.context.scene.display.shading.single_color = (0.8, 0.8, 0.78)
        elif mode == "wireframe":
            configure("BLENDER_WORKBENCH", size, 1)
            wires = wire_copies(radius)
            bpy.context.scene.display.shading.color_type = "OBJECT"
            if glass_objs:  # ghost: the solid copy goes translucent, its wire stays; hide: both
                set_glass_view([o for o in glass_objs], glass_mode)
                if glass_mode == "hide":
                    set_glass_view([c for c in wires if c in glass_objects()], "hide")
        else:
            for o in glass_objs:  # textured shows the real material
                o.hide_render = False
            configure(tex_engine, size, p.get("samples", 32 if tex_engine == "CYCLES" else 16))
        files = []
        for i, (az, el) in enumerate(views):
            cam = make_camera(center, radius, az, el)
            f = os.path.join(OUT, f"view_{mode}_{i}.png")
            render_to(f)
            files.append(os.path.relpath(f, JOB_DIR))
            bpy.data.objects.remove(cam, do_unlink=True)
        for c in wires:
            bpy.data.objects.remove(c, do_unlink=True)
        frames[mode] = files
        times[mode] = {"engine": bpy.context.scene.render.engine, "frames": len(files),
                       "size": size, "seconds": round(time.time() - t0, 3)}
    # animation strips
    anim = {}
    arms = [o for o in bpy.context.scene.objects if o.animation_data is not None or o.type == "ARMATURE"]
    actions = list(bpy.data.actions)[: p.get("max_actions", 3)]
    if actions and arms:
        t0 = time.time()
        configure("BLENDER_WORKBENCH", size, 1)
        bpy.context.scene.display.shading.color_type = "MATERIAL"
        target = next((o for o in arms if o.type == "ARMATURE"), arms[0])
        if target.animation_data is None:
            target.animation_data_create()
        cam = make_camera(center, radius * 1.15, 35, 22)
        for act in actions:
            target.animation_data.action = act
            try:
                if hasattr(target.animation_data, "action_slot") and act.slots:
                    target.animation_data.action_slot = act.slots[0]
            except Exception:  # noqa: BLE001
                pass
            f0, f1 = (int(x) for x in act.frame_range)
            picks = [round(f0 + (f1 - f0) * i / 5) for i in range(6)]
            files = []
            for j, fr in enumerate(picks):
                bpy.context.scene.frame_set(fr)
                f = os.path.join(OUT, f"anim_{act.name}_{j}.png")
                render_to(f)
                files.append([os.path.relpath(f, JOB_DIR), fr])
            anim[act.name] = files
        bpy.data.objects.remove(cam, do_unlink=True)
        bpy.context.scene.frame_set(1)
        times["animation"] = {"engine": "BLENDER_WORKBENCH", "frames": sum(len(v) for v in anim.values()),
                              "size": size, "seconds": round(time.time() - t0, 3)}
    for l in lights:
        bpy.data.objects.remove(l, do_unlink=True)
    return {"frames": frames, "animation": anim, "times": times,
            "views": [{"azimuth": a, "elevation": e} for a, e in views]}


# ---- ops: bake / lod / rig ---------------------------------------------------------------------

def ensure_bake_uvs(o):
    me = o.data
    need = me.uv_layers.active is None
    if not need:
        ev = o.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
        ov, oor, _ = uv_overlap(ev, ev.uv_layers.active)
        o.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh_clear()
        need = ov > 1.0 or oor > 0
    if need:
        uvl = me.uv_layers.new(name="KilnBake")
        me.uv_layers.active = uvl
        uvl.active_render = True
        for other in bpy.context.view_layer.objects:
            other.select_set(False)
        o.hide_set(False)
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        with bpy.context.temp_override(object=o, active_object=o, selected_objects=[o],
                                       selected_editable_objects=[o]):
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.smart_project(island_margin=0.02)
            bpy.ops.object.mode_set(mode="OBJECT")
        for other in [l for l in me.uv_layers if l.name != "KilnBake"]:
            me.uv_layers.remove(other)
        return True
    return False


def per_material_uvs(o):
    """New UV layer where each material slot's faces are unwrapped on their own over 0-1."""
    me = o.data
    uvl = me.uv_layers.new(name="KilnBake")
    me.uv_layers.active = uvl
    uvl.active_render = True
    for other in bpy.context.view_layer.objects:
        other.select_set(False)
    o.hide_set(False)
    o.select_set(True)
    bpy.context.view_layer.objects.active = o
    with bpy.context.temp_override(object=o, active_object=o, selected_objects=[o],
                                   selected_editable_objects=[o]):
        bpy.ops.object.mode_set(mode="EDIT")
        for i in range(len(o.material_slots)):
            o.active_material_index = i
            bpy.ops.mesh.select_all(action="DESELECT")
            bpy.ops.object.material_slot_select()
            bpy.ops.uv.smart_project(island_margin=0.02)
        bpy.ops.object.mode_set(mode="OBJECT")
    for other in [l for l in me.uv_layers if l.name != "KilnBake"]:
        me.uv_layers.remove(other)


def gltf_output_group():
    ng = bpy.data.node_groups.get("glTF Material Output")
    if ng is None:
        ng = bpy.data.node_groups.new("glTF Material Output", "ShaderNodeTree")
        ng.interface.new_socket("Occlusion", in_out="INPUT", socket_type="NodeSocketFloat")
    return ng


def baked_material(name, imgs):
    bm_mat = bpy.data.materials.new(name)
    try:
        bm_mat.use_nodes = True
    except AttributeError:
        pass
    nt = bm_mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")

    def tex(mp, noncolor):
        t = nt.nodes.new("ShaderNodeTexImage")
        t.image = imgs[mp][0]
        if noncolor:
            t.image.colorspace_settings.name = "Non-Color"
        return t

    if "base_color" in imgs:
        nt.links.new(tex("base_color", False).outputs["Color"], bsdf.inputs["Base Color"])
    if "roughness" in imgs:
        nt.links.new(tex("roughness", True).outputs["Color"], bsdf.inputs["Roughness"])
    if "normal" in imgs:
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nt.links.new(tex("normal", True).outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    if "ao" in imgs:
        grp = nt.nodes.new("ShaderNodeGroup")
        grp.node_tree = gltf_output_group()
        nt.links.new(tex("ao", True).outputs["Color"], grp.inputs["Occlusion"])
    if "emission" in imgs:
        nt.links.new(tex("emission", False).outputs["Color"], bsdf.inputs["Emission Color"])
        bsdf.inputs["Emission Strength"].default_value = 1.0
    return bm_mat


def run_bake():
    b = JOB["bake"]
    maps = b.get("maps", ["base_color", "normal", "roughness", "ao"])
    size = int(b.get("size", 512))
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "GPU" if RESULT["device"]["cycles_device"] != "CPU" else "CPU"
    sc.cycles.samples = int(b.get("samples", 32))
    # apply modifiers so the bake matches the exported geometry
    for o in meshes():
        for m in list(o.modifiers):
            if m.type == "ARMATURE":   # keep the rig's deformation; applying it would freeze the mesh
                continue
            k._apply_modifier(o, m)
    # input textures from the image module
    for mat_name, inp in (b.get("inputs") or {}).items():
        targets = [m for m in bpy.data.materials if mat_name in ("*", m.name)]
        for m in targets:
            nt = m.node_tree
            bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if not bsdf:
                continue
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = bpy.data.images.load(P(inp["path"]), check_existing=True)
            tex.interpolation = "Closest" if inp.get("pixelated", True) else "Linear"
            if inp.get("box", True):
                tex.projection = "BOX"
                coord = nt.nodes.new("ShaderNodeTexCoord")
                mapping = nt.nodes.new("ShaderNodeMapping")
                s = float(inp.get("scale", 1.0))
                mapping.inputs["Scale"].default_value = (s, s, s)
                nt.links.new(coord.outputs["Object"], mapping.inputs["Vector"])
                nt.links.new(mapping.outputs["Vector"], tex.inputs["Vector"])
            tint = inp.get("tint", True)
            if tint:  # multiply with the existing base color so palette tints survive
                mix = nt.nodes.new("ShaderNodeMix")
                mix.data_type = "RGBA"
                mix.blend_type = "MULTIPLY"
                mix.inputs["Factor"].default_value = 1.0
                mix.inputs[6].default_value = bsdf.inputs["Base Color"].default_value
                nt.links.new(tex.outputs["Color"], mix.inputs[7])
                nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
            else:
                nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    baked = {}
    t0 = time.time()
    per_mat = bool(b.get("per_material"))
    kinds = {"base_color": "DIFFUSE", "normal": "NORMAL", "roughness": "ROUGHNESS", "ao": "AO",
             "emission": "EMIT"}
    for o in meshes():
        if per_mat:
            per_material_uvs(o)
            made_uv = True
            groups = [(i, m) for i, m in enumerate(o.data.materials) if m]
        else:
            made_uv = ensure_bake_uvs(o)
            groups = [(None, None)]
        alphas = {None: min([k.material_alpha(m) for m in o.data.materials if m] or [1.0])
                  if all(k.material_alpha(m) < 1 for m in o.data.materials if m) else 1.0}
        alphas.update({gi: k.material_alpha(gm) for gi, gm in groups if gm})
        out_maps, out_mats = {}, {}
        for gi, gm in groups:
            suffix = f"_{k_safe(gm.name)}" if per_mat else ""
            imgs = {}
            for mp in maps:
                img = bpy.data.images.new(f"{o.name}{suffix}_{mp}", size, size, alpha=False,
                                          float_buffer=False,
                                          is_data=mp in ("normal", "roughness", "ao"))
                scratch = bpy.data.images.new("_scratch", 4, 4) if per_mat else None
                nodes = []
                for m in o.data.materials:
                    if not m:
                        continue
                    n = m.node_tree.nodes.new("ShaderNodeTexImage")
                    # per material: other slots bake into a scratch image, only this slot's faces
                    # land in img
                    n.image = scratch if (per_mat and m is not gm) else img
                    m.node_tree.nodes.active = n
                    nodes.append((m, n))
                for ob in bpy.context.scene.objects:
                    ob.select_set(ob == o)
                bpy.context.view_layer.objects.active = o
                kw = {"type": kinds[mp], "margin": 4}
                if kinds[mp] == "DIFFUSE":
                    kw["pass_filter"] = {"COLOR"}
                if kinds[mp] == "NORMAL":
                    kw["normal_space"] = "TANGENT"
                bpy.ops.object.bake(**kw)
                fname = f"{k_safe(o.name)}{suffix}_{mp}.png"
                img.filepath_raw = os.path.join(OUT, fname)
                img.file_format = "PNG"
                img.save()
                for m, n in nodes:
                    m.node_tree.nodes.remove(n)
                if scratch:
                    bpy.data.images.remove(scratch)
                imgs[mp] = (img, fname)
            out_mats[gi] = baked_material(f"{o.name}{suffix}_baked", imgs)
            if alphas.get(gi, 1.0) < 1.0:  # keep glass transparent after the bake
                k.set_alpha(out_mats[gi], alphas[gi])
            for mp, (_, fn) in imgs.items():
                out_maps[f"{gm.name}.{mp}" if per_mat else mp] = fn
        if per_mat:
            for gi, bm_mat in out_mats.items():
                o.data.materials[gi] = bm_mat
        else:
            o.data.materials.clear()
            o.data.materials.append(out_mats[None])
        baked[o.name] = {"maps": out_maps, "new_uvs": made_uv}
    RESULT["times"]["bake"] = round(time.time() - t0, 3)
    return {"objects": baked, "size": size, "maps": maps}


def k_safe(name):
    import re
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return s if s and s[0].isalpha() else f"obj_{s}"


def run_lod():
    levels = JOB["lod"]["levels"]
    dg = bpy.context.evaluated_depsgraph_get()
    src = meshes()
    out = []
    base_tris = 0
    for o in src:
        me = o.evaluated_get(dg).to_mesh()
        me.calc_loop_triangles()
        base_tris += len(me.loop_triangles)
        o.evaluated_get(dg).to_mesh_clear()
    for i, ratio in enumerate(levels, start=1):
        copies = []
        for o in src:
            ev = o.evaluated_get(bpy.context.evaluated_depsgraph_get())
            me = bpy.data.meshes.new_from_object(ev)
            c = bpy.data.objects.new(f"{o.name}_LOD{i}", me)
            c.matrix_world = o.matrix_world.copy()
            bpy.context.scene.collection.objects.link(c)
            d = c.modifiers.new("Decimate", "DECIMATE")
            d.decimate_type = "COLLAPSE"
            d.ratio = float(ratio)
            d.use_collapse_triangulate = True
            k._apply_modifier(c, d)
            copies.append(c)
        tris = 0
        for c in copies:
            c.data.calc_loop_triangles()
            tris += len(c.data.loop_triangles)
        fname = f"lod_{i}.glb"
        export_glb(os.path.join(OUT, fname), copies)
        out.append({"level": i, "ratio": ratio, "tris": tris, "file": fname})
        for c in copies:
            bpy.data.objects.remove(c, do_unlink=True)
    return {"base_tris": base_tris, "levels": out}


def _key_bone(arm, bone, frame, rot=None, loc=None):
    pb = arm.pose.bones[bone]
    pb.rotation_mode = "XYZ"
    if rot is not None:
        pb.rotation_euler = rot
        pb.keyframe_insert("rotation_euler", frame=frame)
    if loc is not None:
        pb.location = loc
        pb.keyframe_insert("location", frame=frame)


def _new_action(arm, name):
    act = bpy.data.actions.new(name)
    act.use_fake_user = True
    if arm.animation_data is None:
        arm.animation_data_create()
    arm.animation_data.action = act
    return act


def _rigid_bind(arm, obj, bone):
    vg = obj.vertex_groups.get(bone) or obj.vertex_groups.new(name=bone)
    vg.add(list(range(len(obj.data.vertices))), 1.0, "REPLACE")
    mod = obj.modifiers.new("Armature", "ARMATURE")
    mod.object = arm
    mw = obj.matrix_world.copy()
    obj.parent = arm
    obj.matrix_world = mw


def run_rig():
    r = JOB["rig"]
    kind = r["type"]
    lo, hi = world_bbox()
    size = max(hi - lo)
    ms = meshes()
    arm_data = bpy.data.armatures.new("Armature")
    arm = bpy.data.objects.new("Armature", arm_data)
    bpy.context.scene.collection.objects.link(arm)
    arm.location = (0, 0, 0)
    # the armature becomes the root: move existing root objects under it
    bpy.context.view_layer.objects.active = arm
    for ob in bpy.context.scene.objects:
        ob.select_set(ob == arm)
    bpy.ops.object.mode_set(mode="EDIT")
    eb = arm_data.edit_bones
    root = eb.new("root")
    root.head = ((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z)
    root.tail = root.head + Vector((0, 0, size * 0.25))
    info = {"type": kind, "bones": ["root"]}
    part = None
    if kind == "hinge":
        pname = r.get("part") or next((o.name for o in ms if any(w in o.name.lower()
                                       for w in ("lid", "door", "hatch", "cover"))), None)
        part = bpy.data.objects.get(pname) if pname else None
        if part is None:
            bpy.ops.object.mode_set(mode="OBJECT")
            raise RuntimeError("hinge rig needs a moving part: name an object 'lid'/'door' or "
                               "pass part=<object name>")
        plo, phi = world_bbox([part])
        side = r.get("hinge_side", "back")
        y = phi.y if side == "back" else plo.y
        hinge = Vector(((plo.x + phi.x) / 2, y, plo.z))
        hb = eb.new("hinge")
        hb.head = hinge
        hb.tail = hinge + Vector((0, 0, size * 0.15))
        hb.parent = root
        info["bones"].append("hinge")
        info["hinge_point"] = [round(c, 4) for c in hinge]
        info["part"] = part.name
    elif kind == "biped":
        h = hi.z - lo.z
        cx, cy = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
        w = hi.x - lo.x

        def bone(name, head, tail, par):
            b = eb.new(name)
            b.head, b.tail = Vector(head), Vector(tail)
            b.parent = eb[par] if par else None
            info["bones"].append(name)
            return b
        bone("hips", (cx, cy, lo.z + 0.5 * h), (cx, cy, lo.z + 0.6 * h), "root")
        bone("chest", (cx, cy, lo.z + 0.6 * h), (cx, cy, lo.z + 0.8 * h), "hips")
        bone("head", (cx, cy, lo.z + 0.8 * h), (cx, cy, hi.z), "chest")
        for s, sx in (("L", 1), ("R", -1)):
            bone(f"leg_{s}", (cx + sx * 0.18 * w, cy, lo.z + 0.5 * h), (cx + sx * 0.18 * w, cy, lo.z + 0.05 * h), "hips")
            bone(f"arm_{s}", (cx + sx * 0.3 * w, cy, lo.z + 0.75 * h), (cx + sx * 0.48 * w, cy, lo.z + 0.5 * h), "chest")
    bpy.ops.object.mode_set(mode="OBJECT")
    # bind
    if kind == "hinge":
        for o in ms:
            _rigid_bind(arm, o, "hinge" if o == part or o.parent == part else "root")
    elif kind == "biped":
        for ob in bpy.context.scene.objects:
            ob.select_set(ob in ms or ob == arm)
        bpy.context.view_layer.objects.active = arm
        bpy.ops.object.parent_set(type="ARMATURE_AUTO")
    else:
        for o in ms:
            if o.parent is None or o.parent.type != "MESH":
                _rigid_bind(arm, o, "root")
            else:
                _rigid_bind(arm, o, "root")
    anims = r.get("animations") or {"hinge": ["open", "close"], "spin": ["spin", "idle"],
                                    "biped": ["idle", "walk"], "static": ["idle"]}.get(kind, ["idle"])
    made = []
    for name in anims:
        act = _new_action(arm, name)
        if name in ("open", "close") and kind == "hinge":
            ang = math.radians(float(r.get("open_degrees", 105)))
            # pick the rotation sign that lifts the part's front edge
            pb = arm.pose.bones["hinge"]
            pb.rotation_mode = "XYZ"
            pb.rotation_euler = (ang, 0, 0)
            bpy.context.view_layer.update()
            z_pos = world_bbox([part])[1].z
            pb.rotation_euler = (-ang, 0, 0)
            bpy.context.view_layer.update()
            z_neg = world_bbox([part])[1].z
            sign = 1 if z_pos > z_neg else -1
            seq = [(1, 0.0), (8, 0.7), (16, 0.97), (20, 1.0)]
            if name == "close":
                seq = [(1, 1.0), (10, 0.85), (16, 0.2), (20, 0.0)]
            for fr, t in seq:
                _key_bone(arm, "hinge", fr, rot=(sign * ang * t, 0, 0))
        elif name == "spin":
            for fr, t in ((1, 0.0), (49, 1.0)):
                # the root bone points up the world Z axis, so its local Y is the vertical axis
                _key_bone(arm, "root", fr, rot=(0, 2 * math.pi * t, 0))
            for fc in _fcurves(act):
                for kp in fc.keyframe_points:
                    kp.interpolation = "LINEAR"
        elif name in ("bounce", "bounce_spin") and kind in ("spin", "static"):
            # two hops over 48 frames; bounce_spin also turns one full revolution (linear)
            for fr in range(1, 50, 2):
                hop = abs(math.sin(math.pi * (fr - 1) / 24.0))
                # the root bone points up the world Z axis, so its local Y is vertical
                _key_bone(arm, "root", fr, loc=(0, 0.3 * size * hop, 0),
                          rot=(0, 2 * math.pi * (fr - 1) / 48.0 if name == "bounce_spin" else 0.0, 0))
            for fc in _fcurves(act):
                for kp in fc.keyframe_points:
                    kp.interpolation = "LINEAR"
        elif name == "spin_wobble" and kind in ("spin", "static"):
            # one revolution that eases out over 48 frames, a side-to-side wobble that decays
            # to rest by frame 73 (the root bone points up Z, so local Y is vertical)
            for fr in range(1, 74):
                t = (fr - 1) / 72.0
                spin_t = min((fr - 1) / 48.0, 1.0)
                yaw = 2 * math.pi * (1 - (1 - spin_t) ** 2)
                roll = math.radians(11) * math.sin(2 * math.pi * 3.0 * t) * math.exp(-3.2 * t) * (1 - t) ** 0.5
                _key_bone(arm, "root", fr, rot=(0, yaw, roll))
            for fc in _fcurves(act):
                for kp in fc.keyframe_points:
                    kp.interpolation = "LINEAR"
        elif name == "idle":
            if kind == "biped":
                for fr, t in ((1, 0), (25, 1), (49, 0)):
                    _key_bone(arm, "chest", fr, rot=(math.radians(-3 * t), 0, 0))
                    _key_bone(arm, "hips", fr, loc=(0, 0, -0.01 * size * t))
            else:
                for fr, t in ((1, 0), (25, 1), (49, 0)):
                    _key_bone(arm, "root", fr, loc=(0, 0.04 * size * t, 0))  # local Y is world up
        elif name == "walk" and kind == "biped":
            for fr, t in ((1, 1), (13, -1), (25, 1)):
                _key_bone(arm, "leg_L", fr, rot=(math.radians(28 * t), 0, 0))
                _key_bone(arm, "leg_R", fr, rot=(math.radians(-28 * t), 0, 0))
                _key_bone(arm, "arm_L", fr, rot=(math.radians(-22 * t), 0, 0))
                _key_bone(arm, "arm_R", fr, rot=(math.radians(22 * t), 0, 0))
            for fr, t in ((1, 0), (7, 1), (13, 0), (19, 1), (25, 0)):
                _key_bone(arm, "hips", fr, loc=(0, 0, 0.015 * size * t))
        else:
            log(f"animation {name!r} isn't supported for rig type {kind!r}; skipped")
            bpy.data.actions.remove(act)
            continue
        made.append({"name": name, "frames": [int(x) for x in act.frame_range]})
    if arm.animation_data:
        arm.animation_data.action = None
    for pb in arm.pose.bones:
        pb.rotation_euler = (0, 0, 0)
        pb.location = (0, 0, 0)
    info["animations"] = made
    return info


def _fcurves(act):
    try:
        return list(act.fcurves)
    except AttributeError:  # slotted actions (Blender 4.4+)
        out = []
        for layer in act.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    out += list(bag.fcurves)
        return out


# ---- main -------------------------------------------------------------------------------------

def run_video():
    """Render an animation to PNG frames in out/frames: studio set, model action, particle sprites
    driven by an emitter spec (the same numbers the app receives)."""
    v = JOB["video"]
    fps = int(v.get("fps", 24))
    f0, f1, res = int(v["frame_start"]), int(v["frame_end"]), int(v["resolution"])
    sc = bpy.context.scene
    arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    if arm is not None and v.get("action") in bpy.data.actions:
        act = bpy.data.actions[v["action"]]
        arm.animation_data_create().action = act
        try:
            if hasattr(arm.animation_data, "action_slot") and act.slots:
                arm.animation_data.action_slot = act.slots[0]
        except Exception:  # noqa: BLE001
            pass
    sc.render.engine = "BLENDER_EEVEE"
    sc.eevee.taa_render_samples = int(v.get("samples", 14))
    sc.render.resolution_x = sc.render.resolution_y = res
    sc.render.film_transparent = False
    sc.render.fps = fps
    sc.view_settings.view_transform = "Standard"
    w = bpy.data.worlds.new("kw")
    sc.world = w
    w.use_nodes = True
    bg = w.node_tree.nodes["Background"]
    bg.inputs[0].default_value = (0.04, 0.07, 0.18, 1)
    bg.inputs[1].default_value = 0.8
    bpy.ops.mesh.primitive_circle_add(vertices=48, radius=9, fill_type="NGON", location=(0, 0, 0))
    gm = bpy.data.materials.new("kground")
    gm.use_nodes = True
    gb = gm.node_tree.nodes["Principled BSDF"]
    gb.inputs["Base Color"].default_value = (0.8, 0.86, 0.95, 1)
    gb.inputs["Roughness"].default_value = 0.95
    bpy.context.active_object.data.materials.append(gm)

    def light(loc, energy, color, size):
        d = bpy.data.lights.new("kl", "SUN")
        d.energy, d.color, d.angle = energy, color, size
        o = bpy.data.objects.new("kl", d)
        sc.collection.objects.link(o)
        o.location = loc
        o.rotation_euler = (Vector((0, 0, 0.35)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    light((-2, -2.5, 3), 3.0, (1, 0.97, 0.9), math.radians(8))
    light((2.5, -1.5, 1.2), 0.9, (0.6, 0.75, 1.0), math.radians(20))
    cd = bpy.data.cameras.new("kcam")
    cd.lens = 60
    cam = bpy.data.objects.new("kcam", cd)
    sc.collection.objects.link(cam)
    sc.camera = cam
    cam.location = Vector(v.get("camera_location", (0, -2.15, 0.5)))
    cam.rotation_euler = (Vector(v.get("camera_target", (0, 0, 0.4))) - cam.location).to_track_quat("-Z", "Y").to_euler()

    em = v.get("emitters")
    count = 0
    if em:
        curves = em["curves"]

        def rate_at(name, frame):
            pts = curves[name]
            if frame <= pts[0][0]:
                return pts[0][1]
            for (a, va), (b, vb) in zip(pts, pts[1:]):
                if a <= frame <= b:
                    return va + (vb - va) * (frame - a) / (b - a)
            return pts[-1][1]

        def sprite_mat(name, path, strength):
            m = bpy.data.materials.new(name)
            m.use_nodes = True
            nt = m.node_tree
            b = nt.nodes["Principled BSDF"]
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = bpy.data.images.load(P(path))
            b.inputs["Base Color"].default_value = (0, 0, 0, 1)
            nt.links.new(tex.outputs["Color"], b.inputs["Emission Color"])
            nt.links.new(tex.outputs["Alpha"], b.inputs["Alpha"])
            b.inputs["Emission Strength"].default_value = strength
            b.inputs["Roughness"].default_value = 1.0
            m.surface_render_method = "BLENDED"
            return m
        strength = {"additive": 3.5, "alpha": 1.6}
        mats = {kind: [sprite_mat(f"kp_{kind}_{i}", path, strength[e.get("blend", "additive")])
                       for i, path in enumerate(v["sprites"][kind])] for kind, e in em["emitters"].items()}
        quad = bpy.data.meshes.new("kq")
        quad.from_pydata([(-.5, -.5, 0), (.5, -.5, 0), (.5, .5, 0), (-.5, .5, 0)], [], [(0, 1, 2, 3)])
        quad.uv_layers.new(name="uv")
        for i, uv in enumerate([(0, 0), (1, 0), (1, 1), (0, 1)]):
            quad.uv_layers[0].data[i].uv = uv
        quad.materials.append(next(iter(mats.values()))[0])
        rng = random.Random(em.get("seed", 1))

        def spawn(kind, e, t0):
            nonlocal count
            life = rng.uniform(*e["lifetime_s"])
            sh = e["shape"]
            if sh["type"] == "ellipsoid_shell":
                d = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))).normalized()
                kk = rng.random()
                rad = [a + (b - a) * kk for a, b in zip(sh["radii_min"], sh["radii_max"])]
                c = sh["center"]
                p0 = Vector((c[0] + d.x * rad[0], c[1] + d.y * rad[1], c[2] + d.z * rad[2]))
            else:
                a = rng.uniform(0, 2 * math.pi)
                r = sh["radius"] * math.sqrt(rng.random())
                p0 = Vector((sh["center"][0] + math.cos(a) * r, sh["center"][1] + math.sin(a) * r, sh["center"][2]))
            vel = e["velocity"]
            up = rng.uniform(*vel["up_m_s"]) if "up_m_s" in vel else (
                -rng.uniform(*vel["down_m_s"]) if "down_m_s" in vel else 0.0)
            outv = rng.uniform(*vel["outward_m_s"]) if "outward_m_s" in vel else 0.0
            horiz = Vector((p0.x - sh["center"][0], p0.y - sh["center"][1], 0))
            horiz = horiz.normalized() if horiz.length else horiz
            swirl = vel.get("swirl_rad_s", 0.0)
            sway = vel.get("sway")
            ph = rng.uniform(0, 6.28)
            size = rng.uniform(*e["size_m"])
            ob = bpy.data.objects.new(f"kp_{kind}_{count}", quad)
            count += 1
            sc.collection.objects.link(ob)
            ob.material_slots[0].link = "OBJECT"
            ob.material_slots[0].material = rng.choice(mats[kind])
            fa = 1 + t0 * fps
            fb = fa + life * fps
            frames, ff = [], fa
            while ff < fb:
                frames.append(ff)
                ff += 3
            frames.append(fb)
            for fr in frames:
                t = (fr - fa) / fps
                ang = swirl * t
                pos = Vector((p0.x * math.cos(ang) - p0.y * math.sin(ang),
                              p0.x * math.sin(ang) + p0.y * math.cos(ang), p0.z + up * t)) + horiz * outv * t
                if sway:
                    pos.x += sway["amp_m"] * math.sin(2 * math.pi * sway["hz"] * t + ph)
                u = (fr - fa) / (fb - fa)
                env = math.sin(math.pi * u) if e.get("play_over_life", True) else min(1, u / 0.1, (1 - u) / 0.1)
                ob.location = pos
                ob.rotation_euler = (cam.location - pos).to_track_quat("Z", "Y").to_euler()
                ob.scale = (size * max(env, 0.001),) * 3
                ob.keyframe_insert("location", frame=fr)
                ob.keyframe_insert("rotation_euler", frame=fr)
                ob.keyframe_insert("scale", frame=fr)

        for kind, e in em["emitters"].items():
            t, dt, acc, tend = -e.get("prewarm_s", 0.0), 1.0 / 240, 0.0, (f1 - 1) / fps
            while t < tend:
                acc += rate_at(e["rate_curve"], 1 + max(t, 0) * fps) * dt
                while acc >= 1.0:
                    acc -= 1.0
                    spawn(kind, e, t + rng.uniform(0, dt))
                t += dt
    sc.render.image_settings.file_format = "PNG"
    os.makedirs(os.path.join(OUT, "frames"), exist_ok=True)
    sc.render.filepath = os.path.join(OUT, "frames", "f_")
    sc.frame_start, sc.frame_end = f0, f1
    t0 = time.time()
    bpy.ops.render.render(animation=True)
    return {"frames": f1 - f0 + 1, "particles": count, "seconds": round(time.time() - t0, 2),
            "engine": "BLENDER_EEVEE", "device": RESULT["device"].get("cycles_device")}


def import_base(rel):
    """Import a library model (glTF/GLB, OBJ, FBX) as the starting point; return its objects."""
    path = P(rel)
    before = set(bpy.data.objects)
    ext = os.path.splitext(path)[1].lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path, forward_axis="NEGATIVE_Z", up_axis="Y")
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        raise RuntimeError(f"unsupported base model: {ext}")
    objs = [o for o in bpy.data.objects if o not in before]
    for o in objs:
        o.select_set(False)
    RESULT.setdefault("base_objects", []).extend(o.name for o in objs)
    return objs


def main():
    t_job = time.time()
    random.seed(JOB.get("seed", 0))
    RESULT["device"] = setup_gpu()
    k.PALETTE[:] = JOB.get("palette", [])
    k.PALETTE_NAMES.clear()
    k.PALETTE_NAMES.update(JOB.get("palette_names", {}))
    k.LEGACY.clear()
    k.STYLE.clear()
    k.STYLE.update(JOB.get("style3d", {}))
    mode = JOB["mode"]
    if mode == "build":
        clear_scene()
        g = {"bpy": bpy, "k": k, "math": math, "random": random, "Vector": Vector,
             "Matrix": Matrix, "bmesh": bmesh, "SEED": JOB.get("seed", 0),
             "PALETTE": list(k.PALETTE), "PALETTE_NAMES": dict(k.PALETTE_NAMES), "STYLE": dict(k.STYLE), "__name__": "__kiln_model__"}
        bases = JOB.get("base") or []
        bases = [bases] if isinstance(bases, str) else bases
        g["BASES"] = {}
        for rel in bases:  # each library file once; scripts duplicate objects as needed
            g["BASES"][os.path.splitext(os.path.basename(rel))[0]] = import_base(rel)
        g["BASE"] = [o for objs in g["BASES"].values() for o in objs]
        t = time.time()
        exec(compile(open(P(JOB["script"])).read(), "model_script.py", "exec"), g)
        RESULT["times"]["script"] = round(time.time() - t, 3)
        if not meshes():
            raise RuntimeError("script created no mesh objects")
    else:
        bpy.ops.wm.open_mainfile(filepath=P(JOB["blend_in"]))
        RESULT["device"] = setup_gpu()
    RESULT["model_parts"] = parts_in_scene()
    if JOB.get("only_parts"):
        isolate_parts(JOB["only_parts"])
    for op in JOB.get("ops", []):  # bake / lod / rig, in order
        t = time.time()
        if op == "bake":
            RESULT["bake"] = run_bake()
        elif op == "lod":
            RESULT["lod"] = run_lod()
        elif op == "rig":
            RESULT["rig"] = run_rig()
        RESULT["times"][op] = round(time.time() - t, 3)
    if JOB.get("save", False):
        t = time.time()
        save_blend(os.path.join(OUT, "model.blend"))
        export_glb(os.path.join(OUT, "model.glb"))
        RESULT["times"]["save_export"] = round(time.time() - t, 3)
    for fmt, rel in (JOB.get("export") or {}).items():
        t = time.time()
        {"fbx": export_fbx, "usdz": export_usdz, "glb": export_glb}[fmt](os.path.join(OUT, rel))
        RESULT["times"][f"export_{fmt}"] = round(time.time() - t, 3)
    if JOB.get("check", False):
        RESULT["check"] = run_check()
    if JOB.get("preview"):
        RESULT["preview"] = run_preview()
    if JOB.get("video"):
        RESULT["video"] = run_video()
    RESULT["times"]["job"] = round(time.time() - t_job, 3)
    RESULT["blender"] = bpy.app.version_string
    RESULT["ok"] = True


try:
    main()
except Exception as exc:  # noqa: BLE001
    RESULT["error"] = f"{type(exc).__name__}: {exc}"
    if k.current_part():
        RESULT["error"] += f" (in part {k.current_part()!r})"
    RESULT["traceback"] = traceback.format_exc()[-4000:]
with open(os.path.join(OUT, "result.json"), "w") as f:
    json.dump(RESULT, f, indent=1, default=str)
print("KILN_RESULT_WRITTEN")
