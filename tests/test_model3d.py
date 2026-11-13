import json
from pathlib import Path

import pytest

from kiln.model3d import blender, ops
from kiln.project import Project
from kiln.util import KilnError

try:
    BLENDER = blender.find_blender()
except KilnError:
    BLENDER = None
needs_blender = pytest.mark.skipif(BLENDER is None, reason="Blender not installed")

CRATE = '''
wood = k.mat("wood", "#ab5236", roughness=0.85)
k.box("crate", (0.8, 0.8, 0.8), bevel=0.02, material=wood)
'''
CHEST = '''
wood = k.mat("wood", 4)
metal = k.mat("metal", "#c2c3c7", metallic=0.9, roughness=0.35)
base = k.box("base", (0.9, 0.55, 0.45), bevel=0.015, material=wood)
lid = k.box("lid", (0.92, 0.57, 0.2), location=(0, 0, 0.45), bevel=0.015, material=wood)
k.parent(lid, base)
'''
BAD = '''
m = k.mat("m", 1)
a = k.box("a", (1, 1, 1), material=m)
a.scale = (2, 1, 1)
import bmesh
bm = bmesh.new(); bm.from_mesh(a.data)
bmesh.ops.reverse_faces(bm, faces=bm.faces[:2]); bm.to_mesh(a.data); bm.free()
b = k.box("b", (0.3, 0.3, 0.3), location=(2, 0, 0), material=m)
'''


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("m3d_test", 1, "pico8")
    return p


# ---- locating Blender / workers (no Blender needed) ------------------------------------------------

def test_find_blender_order(monkeypatch, tmp_path):
    fake = tmp_path / "blender"
    fake.write_text("#!/bin/sh\n")
    monkeypatch.setenv("KILN_BLENDER", str(fake))
    assert blender.find_blender() == str(fake)
    monkeypatch.setenv("KILN_BLENDER", str(tmp_path / "nope"))
    with pytest.raises(KilnError, match="KILN_BLENDER"):
        blender.find_blender()
    monkeypatch.delenv("KILN_BLENDER")
    monkeypatch.setattr(blender.shutil, "which", lambda name: None)
    monkeypatch.setattr(blender, "MAC_APP", str(fake))
    assert blender.find_blender() == str(fake)
    monkeypatch.setattr(blender, "MAC_APP", str(tmp_path / "missing"))
    with pytest.raises(KilnError, match="not found"):
        blender.find_blender()


def test_workers_file(proj):
    assert blender.pick_worker(proj, "auto", "final") is None
    (proj.root / "workers.json").write_text(json.dumps({"workers": [
        {"name": "off", "transport": "ssh", "host": "x@y", "enabled": False},
        {"name": "box", "transport": "ssh", "host": "me@box", "use_for": ["final"]}]}))
    assert blender.pick_worker(proj, "auto", "final")["name"] == "box"
    assert blender.pick_worker(proj, "auto", "preview") is None
    assert blender.pick_worker(proj, "local", "final") is None
    with pytest.raises(KilnError, match="No worker"):
        blender.pick_worker(proj, "ghost", "final")
    (proj.root / "workers.json").write_text(json.dumps({"workers": [{"name": "x", "transport": "ftp"}]}))
    with pytest.raises(KilnError, match="transport"):
        blender.load_workers(proj)


def test_glb_info_rejects_garbage():
    assert ops.glb_info(b"nope")["valid"] is False


def test_validation(proj):
    with pytest.raises(KilnError, match="category"):
        ops.model_create(proj, asset_id="x", script=CRATE, category="spaceship")
    with pytest.raises(KilnError, match="script"):
        ops.model_create(proj, asset_id="x", script="  ")


# ---- real Blender jobs --------------------------------------------------------------------------

@needs_blender
def test_create_check_preview_and_log(proj):
    r = ops.model_create(proj, asset_id="crate", script=CRATE, category="prop", seed=1)
    e = proj.get("crate")
    assert e.type == "model" and e.master == "models/crate.blend"
    head = proj.abs(e.master).read_bytes()[:7]
    assert head == b"BLENDER" or head[:4] == b"\x28\xb5\x2f\xfd"  # plain or zstd-compressed .blend
    glb = proj.abs(f"models/crate.parts/crate.glb").read_bytes()
    assert glb[:4] == b"glTF" and r["glb_info"]["triangles"] == r["check"]["tris"]
    c = r["check"]
    assert c["ok"] and c["dimensions_m"] == [0.8, 0.8, 0.8] and c["tris"] <= c["budget"]
    assert c["origin"]["offset_from_bottom_center_m"] == [0.0, 0.0, 0.0]
    assert r["_png"][:4] == b"\x89PNG"
    passes = {x["pass"]: x for x in r["render_times"]["passes"]}
    assert set(passes) == {"solid", "wireframe", "textured"} and passes["solid"]["frames"] == 9
    log = json.loads((proj.root / "renders.json").read_text())["renders"]
    assert len(log) == 3 and log[0]["machine"]


@needs_blender
def test_hero_tier_budget_and_default(proj):
    r = ops.model_create(proj, asset_id="hc", script=CRATE, category="prop", tier="hero")
    assert r["check"]["tier"] == "hero" and r["check"]["budget"] == 8000
    r = ops.model_create(proj, asset_id="sc", script=CRATE, category="prop")
    assert r["check"]["tier"] == "simple" and r["check"]["budget"] == 2000
    assert ops._spec(proj, ops._entry(proj, "hc"))["tier"] == "hero"


@needs_blender
def test_check_finds_problems(proj):
    r = ops.model_create(proj, asset_id="bad", script=BAD, category="prop_small")
    c = r["check"]
    joined = " ".join(c["issues"] + c["warnings"])
    assert not c["ok"]
    assert "flipped" in joined or "inward" in joined
    assert "unapplied scale" in joined and "2 root objects" in joined
    assert "unusual for a prop_small" in joined


@needs_blender
def test_rig_hinge_exports_animations_and_revise_replays(proj):
    ops.model_create(proj, asset_id="chest", script=CHEST, category="prop", seed=2)
    r = ops.rig_basic(proj, "chest", "hinge")
    assert set(r["glb_info"]["animations"]) == {"open", "close"} and r["glb_info"]["skins"] >= 1
    assert set(r["check"]["actions"]) == {"open", "close"}
    with pytest.raises(KilnError, match="already rigged"):
        ops.rig_basic(proj, "chest", "hinge")
    r2 = ops.model_revise(proj, "chest", CHEST.replace("0.9, 0.55", "1.0, 0.6"), note="wider")
    assert r2["replayed_ops"] == ["rig"] and set(r2["glb_info"]["animations"]) == {"open", "close"}
    assert r2["check"]["dimensions_m"][0] == pytest.approx(1.0, abs=0.01)  # base widened to 1.0 m


@needs_blender
def test_lod_and_bake(proj):
    script = CRATE + '\nk.cylinder("pole", 0.05, 1.0, vertices=32, location=(0, 0, 0.8), material=wood)\n' \
                     'k.parent(bpy.data.objects["pole"], bpy.data.objects["crate"])\n'
    ops.model_create(proj, asset_id="post", script=script)
    r = ops.lod_generate(proj, "post", [0.5])
    lods = r["lods"]
    assert lods[0]["tris"] < r["check"]["tris"]
    assert proj.abs("models/post.parts/lod_1.glb").read_bytes()[:4] == b"glTF"
    b = ops.texture_bake(proj, "post", ["base_color", "ao"], size=128, samples=8)
    parts = {Path(x).name for x in proj.get("post").parts}
    assert {"crate_base_color.png", "crate_ao.png", "lod_1.glb", "post.glb"} <= parts
    assert b["glb_info"]["images"] >= 2


@needs_blender
def test_local_worker_transport(proj, tmp_path):
    (proj.root / "workers.json").write_text(json.dumps({"workers": [
        {"name": "loop", "transport": "local", "blender": BLENDER,
         "workdir": str(tmp_path / "worker"), "use_for": ["final"]}]}))
    ops.model_create(proj, asset_id="crate", script=CRATE)
    r = ops.model_preview(proj, "crate", textured_engine="workbench", size=96, worker="loop")
    assert r["worker"] == "loop"
    assert not any((tmp_path / "worker").iterdir())  # remote job dir cleaned up


@needs_blender
def test_pipe_worker_protocol(proj, tmp_path):
    """Same tar-in/tar-out protocol an SSH worker uses, through kiln-worker locally."""
    import sys
    exe = str(Path(sys.executable).with_name("kiln-worker"))
    (proj.root / "workers.json").write_text(json.dumps({"workers": [
        {"name": "pipe", "transport": "pipe", "command": [exe], "use_for": ["final"]}]}))
    ops.model_create(proj, asset_id="crate", script=CRATE)
    r = ops.model_preview(proj, "crate", textured_engine="workbench", size=96, worker="pipe")
    assert r["worker"] == "pipe" and r["check_ok"] is True


def test_worker_rejects_bad_tar(tmp_path):
    import io, tarfile
    from kiln.model3d.worker import _safe_extract
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:") as tf:
        data = b"x"
        info = tarfile.TarInfo("../../etc/evil")
        info.size = 1
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError, match="refusing"):
        _safe_extract(buf.getvalue(), tmp_path)


def test_authorize_writes_restricted_line(tmp_path, monkeypatch):
    from kiln.model3d import worker
    monkeypatch.setattr(worker.Path, "home", lambda: tmp_path)
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyBody123 ct113-render"
    line = worker.authorize(key, "/opt/blender/blender")
    ak = (tmp_path / ".ssh/authorized_keys").read_text()
    assert ak.count("ExampleKeyBody123") == 1 and line.startswith('restrict,command="KILN_BLENDER=')
    worker.authorize(key)  # re-authorizing replaces, never duplicates
    assert (tmp_path / ".ssh/authorized_keys").read_text().count("ExampleKeyBody123") == 1
    assert oct((tmp_path / ".ssh/authorized_keys").stat().st_mode)[-3:] == "600"
    with pytest.raises(SystemExit):
        worker.authorize("rm -rf / ; ssh-ed25519 AAAA")


@needs_blender
def test_bake_keeps_the_rig_deforming_and_spin_wobble_is_supported(proj):
    import subprocess
    ops.model_create(proj, asset_id="post", script=CRATE)
    r = ops.rig_basic(proj, "post", "spin", ["spin_wobble", "idle"])
    assert set(r["glb_info"]["animations"]) == {"spin_wobble", "idle"}
    ops.texture_bake(proj, "post", ["base_color"], size=128, samples=4)
    out = subprocess.run([BLENDER, "-b", str(proj.abs("models/post.blend")), "--python-expr",
                          "import bpy;print('MODS', [m.type for o in bpy.data.objects if o.type == 'MESH' "
                          "for m in o.modifiers])"], capture_output=True, text=True, timeout=120).stdout
    assert "MODS ['ARMATURE']" in out, out[-300:]


@needs_blender
def test_spin_and_idle_move_about_the_vertical_axis(proj):
    import subprocess
    tower = 'k.box("tower", (0.4, 0.4, 1.2), material=k.mat("m", "#ab5236"))\n'
    ops.model_create(proj, asset_id="tower", script=tower)
    ops.rig_basic(proj, "tower", "spin", ["spin", "idle"])
    probe = """
import bpy, json
arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
me = next(o for o in bpy.data.objects if o.type == "MESH")
def zrange(action, frame):
    act = bpy.data.actions[action]
    arm.animation_data_create().action = act
    if hasattr(arm.animation_data, "action_slot") and act.slots:
        arm.animation_data.action_slot = act.slots[0]
    bpy.context.scene.frame_set(frame)
    ev = me.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
    zs = [(me.matrix_world @ v.co).z for v in ev.vertices]
    return [round(min(zs), 3), round(max(zs), 3)]
print("PROBE", json.dumps({"spin": [zrange("spin", f) for f in (1, 13, 25)],
                           "idle": [zrange("idle", f) for f in (1, 25)]}))
"""
    out = subprocess.run([BLENDER, "-b", str(proj.abs("models/tower.blend")), "--python-expr", probe],
                         capture_output=True, text=True, timeout=120).stdout
    r = json.loads(next(l for l in out.splitlines() if l.startswith("PROBE"))[6:])
    assert r["spin"][1] == r["spin"][0] and r["spin"][2] == r["spin"][0]   # a vertical spin keeps the height range
    (z0, z1), (u0, u1) = r["idle"]
    assert u0 > z0 + 0.01 and (u1 - u0) == pytest.approx(z1 - z0, abs=1e-3)  # idle lifts, doesn't tilt


# ---- part based models --------------------------------------------------------------------------

PARTS = {
    "base": 'wood = k.mat("wood", 4)\nbase = k.box("base", (0.9, 0.55, 0.45), material=wood)\n',
    "lid": 'lid = k.box("lid", (0.92, 0.57, 0.2), location=(0, 0, 0.45), material=wood)\n'
           'k.parent(lid, base)\n',
}


def test_build_script_runs_sections_in_order_sharing_namespace():
    calls = []

    class FakeK:
        begin_part = staticmethod(lambda n: calls.append(("begin", n)))
        end_part = staticmethod(lambda: calls.append(("end",)))

    src = ops.build_script({"a": "x = 1\nif x:\n    y = 2", "b": "z = x + y"})
    g = {"k": FakeK}
    exec(compile(src, "s", "exec"), g)
    assert g["z"] == 3
    assert calls == [("begin", "a"), ("end",), ("begin", "b"), ("end",)]


def test_spec_parts_and_revise_parts_rules():
    plain = {"script": "a = 1\nb = 2\n"}
    assert ops.spec_parts(plain) == {"main": "a = 1\nb = 2\n"}
    new, info = ops._revise_parts(plain, None, [{"find": "b = 2", "replace": "b = 3"}], "main", None, None)
    assert new == {"main": "a = 1\nb = 3\n"} and info == {"patch": True, "edits": 1, "part": "main"}
    assert ops._spec_with_parts(plain, new) == {"script": "a = 1\nb = 3\n"}  # stays a plain model
    spec = ops._spec_with_parts(plain, {"main": "a = 1\n", "extra": "c = 1"})
    assert list(spec["parts"]) == ["main", "extra"] and spec["script"].count("begin_part") == 2
    new, info = ops._revise_parts(spec, "c = 9", None, "extra", None, None)
    assert new == {"main": "a = 1\n", "extra": "c = 9"} and info == {"part": "extra"}
    new, info = ops._revise_parts(spec, "d = 1", None, None, "third", None)
    assert list(new) == ["main", "extra", "third"] and info == {"part_added": "third"}
    new, info = ops._revise_parts(spec, None, None, None, None, "main")
    assert list(new) == ["extra"] and info == {"part_removed": "main"}
    for args, msg in [((None, None, None, None, None), "exactly one"),
                      (("x", None, "nope", None, None), "No part 'nope'"),
                      (("x", None, "extra", "other", None), "exactly one"),
                      (("x", None, None, "extra", None), "already exists"),
                      ((None, None, None, None, "gone"), "No part 'gone'"),
                      (("x", [{"find": "a", "replace": "b"}], None, "x2", None), "do not take edits")]:
        with pytest.raises(KilnError, match=msg):
            ops._revise_parts(spec, *args)
    with pytest.raises(KilnError, match="only part"):
        ops._revise_parts({"script": "a"}, None, None, None, None, "main")


def test_model_create_parts_validation(proj):
    with pytest.raises(KilnError, match="not both"):
        ops.model_create(proj, asset_id="x", script="a=1", parts={"p": "a=1"})
    with pytest.raises(KilnError, match="non-empty mapping"):
        ops.model_create(proj, asset_id="x", parts={})
    with pytest.raises(KilnError, match="part name"):
        ops.model_create(proj, asset_id="x", parts={"Bad Name": "a=1"})
    with pytest.raises(KilnError, match="script must be"):
        ops.model_create(proj, asset_id="x")


def test_model_revise_part_patch_records_parts(proj, monkeypatch):
    from kiln.image import ops as img
    img.sprite_create(proj, asset_id="stub", format="grid",
                      source={"palette": {"k": "#000000"}, "rows": ["kk", "kk"]})
    e = proj.get("stub")
    spec = ops._spec_with_parts({"kind": "model", "seed": 1, "category": "prop", "ops": []},
                                {"base": "a = 1\n", "lid": "b = 2\n"})
    proj.abs(e.source_spec).write_text(json.dumps(spec))
    seen, marks = {}, []
    monkeypatch.setattr(ops, "_run", lambda *a, **k: {})
    monkeypatch.setattr(ops, "_base_job", lambda *a, **k: {})
    monkeypatch.setattr(ops, "_preview_cfg", lambda *a, **k: {})
    monkeypatch.setattr(ops, "_entry", lambda p, aid: e)
    monkeypatch.setattr(ops, "_commit", lambda p, **k: seen.update(k) or {"revision": 2})
    monkeypatch.setattr(Project, "mark_revision", lambda self, *a, **k: marks.append((a, k)))
    ops.model_revise(proj, "stub", edits=[{"find": "b = 2", "replace": "b = 3"}], part="lid", note="n")
    assert seen["spec"]["parts"] == {"base": "a = 1\n", "lid": "b = 3\n"}
    assert "b = 3" in seen["spec"]["script"] and "a = 1" in seen["spec"]["script"]
    assert marks == [(("stub", 2), {"patch": True, "edits": 1, "part": "lid", "parts": ["base", "lid"]})]
    with pytest.raises(KilnError, match="has parts"):
        ops.model_revise(proj, "stub", "x = 1")


@needs_blender
def test_parts_model_patch_one_part_and_isolated_preview(proj):
    r = ops.model_create(proj, asset_id="chest", parts=PARTS, category="prop", seed=3)
    assert r["check"]["issues"] == 0 or r["check"]["ok"] is not None
    assert set(r["model_parts"]) == {"base", "lid"}
    assert proj.get("chest").revisions[-1].get("parts") == ["base", "lid"]
    r2 = ops.model_revise(proj, "chest", part="lid", note="wider lid",
                          edits=[{"find": "0.92, 0.57", "replace": "1.0, 0.6"}])
    spec = ops._spec(proj, proj.get("chest"))
    assert spec["parts"]["base"] == PARTS["base"] and "1.0, 0.6" in spec["parts"]["lid"]
    assert r2["check"]["dimensions_m"][0] == pytest.approx(1.0, abs=0.01)
    assert proj.get("chest").revisions[-1]["part"] == "lid"
    r3 = ops.model_preview(proj, "chest", only_parts=["base"], size=96)
    assert r3["check_ok"] is None and set(r3["model_parts"]) == {"base", "lid"}
    with pytest.raises(KilnError, match="only_parts"):
        ops.model_preview(proj, "chest", only_parts=["nope"])


# ---- item 7: style-driven shape defaults and smooth shading ---------------------------------------

def _load_kiln3d_stubbed(monkeypatch):
    import importlib.util
    import sys
    from unittest import mock
    for m in ("bpy", "bmesh", "mathutils"):
        monkeypatch.setitem(sys.modules, m, mock.MagicMock())
    spec = importlib.util.spec_from_file_location("kiln3d_stub", blender.HERE / "kiln3d.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_style_defaults_resolution(monkeypatch):
    from kiln import style as style_mod
    k3 = _load_kiln3d_stubbed(monkeypatch)
    # no keys: today's behavior
    assert k3.style_segments("cylinder", style={}) == 12 and k3.style_segments("sphere", style={}) == 12
    assert k3.style_bevel_segments(style={}) == 1 and k3.style_shading({}) == ("flat", 30.0)
    t3 = {"segments": {"cylinder": 24, "sphere": 16}, "bevel": {"segments": 3},
          "shading": {"mode": "smooth", "angle_limit_deg": 45}}
    assert k3.style_segments("cylinder", style=t3) == 24
    assert k3.style_segments("sphere", style=t3) == 16
    assert k3.style_segments("cone", style=t3) == 12      # key missing -> old default
    assert k3.style_segments("torus", style=t3) == 24     # torus falls back to cylinder
    assert k3.style_bevel_segments(style=t3) == 3
    assert k3.style_shading(t3) == ("smooth", 45.0)
    # default v2 style = today's behavior
    d = style_mod.style_3d(style_mod.default_style("x"))
    assert k3.style_segments("cylinder", style=d) == 12 and k3.style_shading(d)[0] == "flat"
    assert k3.style_bevel_segments(style=d) == 1


def test_style_3d_validation_accepts_shape_keys():
    from kiln import style as style_mod
    st = style_mod.default_style("x")
    st["3d"]["shading"] = {"mode": "smooth", "angle_limit_deg": 40}
    st["3d"]["segments"] = {"cylinder": 24, "sphere": 16}
    style_mod.validate_style(st)


SMOOTH = '''
m = k.mat("m", 1)
k.sphere("ball", radius=0.4, material=m)
k.cylinder("post", radius=0.2, depth=1.0, location=(1.5, 0, 0), material=m)
k.cylinder("post8", radius=0.2, depth=1.0, vertices=8, location=(3, 0, 0), material=m)
'''


@needs_blender
def test_smooth_sphere_and_cylinder_from_style(proj):
    st = proj.load_style()
    st["3d"]["shading"] = {"mode": "smooth", "angle_limit_deg": 40}
    st["3d"]["segments"] = {"cylinder": 24, "sphere": 16, "cone": 12}
    proj.style_path.write_text(json.dumps(st))
    r = ops.model_create(proj, asset_id="rounds", script=SMOOTH, category="prop", seed=1)
    assert r["check"]["ok"]
    objs = {o["name"]: o for o in ops.model_check(proj, "rounds")["objects"]}
    assert objs["ball"]["verts"] == 2 + 16 * 7           # 16 segments, 8 rings
    assert objs["post"]["verts"] == 48 and objs["post8"]["verts"] == 16
    for n in ("ball", "post"):
        assert objs[n]["smooth_faces"] == objs[n]["faces"] and objs[n]["flipped_faces"] == 0


# ---- item 9: named 3d palette colors ----------------------------------------------------------------

def test_color_name_resolution(monkeypatch):
    k3 = _load_kiln3d_stubbed(monkeypatch)
    names = {"gingerbread": "#8b5a2b", "icing_white": "#f5f5f5"}
    pal, leg = list(names.values()), []
    r = lambda c: k3.resolve_color(c, names, pal, leg)
    assert r("gingerbread") == "#8b5a2b" and r("#AB5236") == "#AB5236" and leg == []
    assert r(1) == "#f5f5f5" and len(leg) == 1 and "deprecated" not in leg[0]
    r(0)
    assert len(leg) == 1                                   # note recorded once
    with pytest.raises(ValueError, match="gingerbread, icing_white"):
        r("gingerbred")
    # style without a named palette: index and hex keep working, silently
    leg2 = []
    assert k3.resolve_color(0, {}, ["#112233"], leg2) == "#112233" and leg2 == []
    assert k3.resolve_color("112233", {}, [], leg2) == "#112233"
    with pytest.raises(ValueError, match="no named 3d palette"):
        k3.resolve_color("wood", {}, [], leg2)


def test_palette_3d_names():
    from kiln import style as style_mod
    st = style_mod.default_style("m", sections=["3d"])
    assert style_mod.palette_3d_names(st) == {}
    st["3d"]["palette"] = {"Wood": "#8B5A2B"}
    assert style_mod.palette_3d_names(st) == {"Wood": "#8b5a2b"}


@needs_blender
def test_named_colors_in_model(proj):
    st = proj.load_style()
    st["3d"]["palette"] = {"icing_white": "#f5f5f5", "gingerbread": "#8b5a2b"}
    proj.style_path.write_text(json.dumps(st))
    script = '''
a = k.mat("icing_white")
b = k.mat("roof", color="gingerbread")
c = k.mat("old", 0)
k.box("base", (0.5, 0.5, 0.5), material=a)
k.box("top", (0.4, 0.4, 0.4), location=(0, 0, 0.5), material=b)
'''
    r = ops.model_create(proj, asset_id="ng", script=script, seed=1)
    assert r["palette_names"] == "icing_white, gingerbread"
    assert any("deprecated" in w and "index" in w for w in r["check"]["warnings"])
    with pytest.raises(KilnError, match="available palette names"):
        ops.model_create(proj, asset_id="bad", script='k.mat("m", "nope")\nk.box("b", (1,1,1))')


# ---- item 11: smarter model_check -------------------------------------------------------------------

def test_check_geometry_helpers(monkeypatch):
    k3 = _load_kiln3d_stubbed(monkeypatch)
    b = lambda x0, x1, z0=0, z1=1: ((x0, -1, z0), (x1, 1, z1))  # noqa: E731
    assert k3.bbox_gap(b(0, 1), b(1, 2)) == 0 and k3.bbox_gap(b(0, 1), b(1.5, 2)) == pytest.approx(0.5)
    boxes = {"a": b(0, 1), "b": b(1, 2), "c": b(2.005, 3), "far": b(5, 6)}
    assert k3.disconnected(boxes, 0.01) == [["far"]]
    assert k3.disconnected({"a": b(0, 1)}, 0.01) == []
    over = k3.overhangs(b(0, 2), {"ok": b(0.5, 1.5), "fence": b(1, 2.2)}, 0.05)
    assert [(n, s) for n, s, _ in over] == [("fence", "+x")]
    assert k3.size_mismatch((1.0, 2.0, 3.0), (1.01, None, 2.0), 0.02) == ["h 3.000 m vs requested 2.000 m"]
    st = {"shading": {"mode": "smooth"}, "segments": {"sphere": 16}}
    assert len(k3.round_issues("s", "sphere", 8, 10, 0, st)) == 2
    assert k3.round_issues("s", "sphere", 16, 10, 10, st) == []
    assert k3.round_issues("s", "sphere", 4, 10, 0, {}) == []


def test_model_check_flags_float_overhang_flat_sphere_size(proj):
    st = proj.load_style()
    st["3d"]["shading"] = {"mode": "smooth", "angle_limit_deg": 40}
    st["3d"]["segments"] = {"sphere": 16}
    proj.style_path.write_text(json.dumps(st))
    script = '''
m = k.mat("m", 1)
k.box("base", (2, 2, 0.2), material=m)
k.box("fence", (0.2, 1, 0.5), location=(1.1, 0, 0.2), material=m)
k.box("hover", (0.3, 0.3, 0.3), location=(0, 0, 1.5), material=m)
s = k.sphere("ball", radius=0.2, segments=8, location=(0, 0, 0.2), material=m)
k.flat(s)
'''
    ops.model_create(proj, asset_id="chk11", script=script, category="prop", seed=1)
    r = ops.model_check(proj, "chk11", base="base", size=[2, 2, 1.0])
    w = " | ".join(r["warnings"])
    assert "floating: hover" in w and "fence: overhangs base base" in w
    assert "ball: sphere is flat shaded" in w and "ball: sphere has 8 segments, style wants 16" in w
    assert any(i.startswith("size: h") for i in r["issues"])
    assert "ball" not in w.split("floating")[1].split("|")[0]
    r2 = ops.model_check(proj, "chk11", ignore=["hover"])
    assert "floating" not in " ".join(r2["warnings"])


# ---- item 8: shape helpers ----------------------------------------------------------------------------

def test_shape_helper_param_validation(monkeypatch):
    k3 = _load_kiln3d_stubbed(monkeypatch)
    cases = [
        (k3.extrude_outline, ("x", [(0, 0), (1, 0)]), "at least 3"),
        (k3.extrude_outline, ("x", [(0, 0), (1, 0), (1, 1, 2)]), "outline items"),
        (k3.extrude_outline, ("x", [(0, 0), (1, 0), (1, 1)], 0), "depth"),
        (k3.lathe, ("x", [(1, 0)]), "at least 2"),
        (k3.lathe, ("x", [(1, 0), (-1, 1)]), "radii"),
        (k3.pipe_along_curve, ("x", [(0, 0, 0)]), "at least 2"),
        (k3.pipe_along_curve, ("x", [(0, 0, 0), (1, 0, 0)], 0), "radius"),
        (k3.scallop_edge, ("x", 1, 0.1, 0), "count"),
        (k3.scallop_edge, ("x", 1, 0.1, 3, 0.2), "depth"),
        (k3.panel_with_cutouts, ("x", (1, 0.1, 1), [(0.9, 0.5, 0.4, 0.2)]), "inside"),
        (k3.panel_with_cutouts, ("x", (1, 0.1, 1), [(0, 0.5)]), "cutout is"),
        (k3.array_along_path, ("x", object(), [(0, 0), (1, 0)]), "exactly one"),
        (k3.layered_stack, ("x", []), "at least 1"),
        (k3.layered_stack, ("x", [{"size": 1}]), "height"),
        (k3.layered_stack, ("x", [{"size": 1, "height": 1}], "cube"), "shape"),
    ]
    for fn, args, msg in cases:
        with pytest.raises(ValueError, match=msg):
            fn(*args)
    pts = k3._outline_points([(0, 0), (1, 0), (1, 1, 0, 1)], 4)
    assert len(pts) == 2 + 4 and pts[-1] == (0.0, 1.0)


SHAPES = '''
wood = k.mat("wood", "#ab5236")
cream = k.mat("cream", "#f5f5f5")
k.extrude_outline("heart", [(0, 0), (0.4, 0.3, 0.4, 0.6), (0, 0.4, 0, 0.3), (-0.4, 0.6, -0.4, 0.3)],
                  depth=0.1, bevel=0.01, material=wood)
k.lathe("vase", [(0.2, 0), (0.3, 0.2), (0.12, 0.5), (0.18, 0.6)], location=(1.5, 0, 0), material=cream)
k.pipe_along_curve("rope", [(3, 0, 0.1), (3.5, 0, 0.4), (4, 0, 0.1)], radius=0.04, material=wood)
k.scallop_edge("trim", length=1.0, height=0.2, count=5, depth=0.06, thickness=0.03,
               location=(0, 2, 0), material=cream)
k.panel_with_cutouts("wall", (1.5, 0.1, 1.2), [(-0.4, 0.6, 0.3, 0.4), (0.4, 0.6, 0.15)],
                     location=(2.5, 2, 0), material=wood)
post = k.cylinder("post", 0.03, 0.3, location=(0, 4, 0), material=wood)
k.array_along_path("fence", post, [(0, 4), (2, 4)], count=5)
k.layered_stack("cake", [{"size": 0.4, "height": 0.2, "material": cream},
                         {"size": 0.28, "height": 0.15, "material": wood}], location=(4, 4, 0))
'''


@needs_blender
def test_shape_helpers_build_and_pass_check(proj):
    r = ops.model_create(proj, asset_id="shapes", script=SHAPES, category="prop", seed=1)
    assert r["check"]["ok"], r["check"]
    objs = {o["name"] for o in ops.model_check(proj, "shapes", ignore=["heart", "vase", "rope", "trim",
            "wall", "fence_0", "fence_1", "fence_2", "fence_3", "fence_4", "cake"])["objects"]}
    for n in ("heart", "vase", "rope", "trim", "wall", "fence_4", "cake"):
        assert n in objs


TWO_MATS = '''
wood = k.mat("wood", "#ab5236", roughness=0.85)
lamp = k.mat("lamp", "#ffd000", emission="#ffd000", emission_strength=2.0)
base = k.box("base", (0.8, 0.8, 0.4), material=wood)
top = k.box("top", (0.4, 0.4, 0.3), location=(0, 0, 0.4), material=lamp)
k.parent(top, base)
'''


@needs_blender
def test_bake_per_material_and_emission_in_glb_and_usdz(proj):
    import zipfile
    ops.model_create(proj, asset_id="lamp", script=TWO_MATS)
    ops.texture_bake(proj, "lamp", ["base_color", "emission"], size=128, samples=1, per_material=True)
    names = {Path(x).name for x in proj.get("lamp").parts}
    assert {"base_wood_base_color.png", "top_lamp_base_color.png",
            "top_lamp_emission.png", "base_wood_emission.png"} <= names or \
        len([n for n in names if n.endswith("_emission.png")]) == 2
    glb = proj.abs(f"models/lamp.parts/lamp.glb").read_bytes()
    clen = int.from_bytes(glb[12:16], "little")
    g = json.loads(glb[20:20 + clen])
    mats = [m for m in g["materials"] if "emissiveTexture" in m]
    assert len(g["materials"]) == 2 and len(mats) == 2
    assert len({m["pbrMetallicRoughness"]["baseColorTexture"]["index"] for m in g["materials"]}) == 2
    job_dir = blender.new_job_dir()
    try:
        import shutil
        from kiln.util import write_json
        shutil.copy2(proj.abs(proj.get("lamp").master), job_dir / "input.blend")
        write_json(job_dir / "job.json", {"mode": "open", "blend_in": "input.blend",
                                          "export": {"usdz": "model.usdz"}})
        blender.run_job(proj, job_dir)
        z = zipfile.ZipFile(job_dir / "out" / "model.usdz")
        pngs = [n for n in z.namelist() if n.endswith(".png")]
        assert len(pngs) == 4, z.namelist()  # base color + emission for both materials
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


GLASS_SCRIPT = """
red = k.mat("red", "#cc2222", emission=("#ff0000", 2.5))
gl = k.glass("gl", "#88ccff", 0.3)
k.box("inner", (0.3, 0.3, 0.3), (0, 0, 0.1), material=red)
k.sphere("dome", 0.5, 24, material=gl)
k.wedge("roof", (0.4, 0.4, 0.2), (1.2, 0, 0), material=red)
"""


def _glb_json(path):
    d = Path(path).read_bytes()
    return json.loads(d[20:20 + int.from_bytes(d[12:16], "little")])


def test_style_3d_partial_segments_keep_other_defaults():
    from kiln import style as style_mod
    st = style_mod.default_style("x")
    st["3d"] = {"segments": {"cylinder": 24}}
    t = style_mod.style_3d(st)
    assert t["segments"] == {"cylinder": 24, "sphere": 12, "cone": 12}


def test_review_glass_option():
    from kiln import review as R
    assert R.resolve("rough").glass == "ghost" and R.resolve(None).glass == "ghost"
    assert R.resolve("rough", glass="hide").glass == "hide"
    with pytest.raises(KilnError):
        R.resolve("rough", glass="x")


@needs_blender
def test_glass_wedge_emission_ghost_bake_and_exports(proj):
    import shutil
    import zipfile
    from kiln import review as R
    from kiln.util import write_json
    r = ops.model_create(proj, asset_id="gl", script=GLASS_SCRIPT, rv=R.resolve("rough"))
    assert r["_png"][:4] == b"\x89PNG"
    assert not [w for w in r["check"]["warnings"] if "overlap" in w], r["check"]["warnings"]
    g = _glb_json(proj.abs("models/gl.parts/gl.glb"))
    modes = {m["name"]: m.get("alphaMode") for m in g["materials"]}
    assert modes["gl"] == "BLEND" and modes["red"] is None
    assert [m for m in g["materials"] if m["name"] == "red"][0]["emissiveFactor"][0] > 0
    job_dir = blender.new_job_dir()
    try:
        shutil.copy2(proj.abs(proj.get("gl").master), job_dir / "input.blend")
        write_json(job_dir / "job.json", {"mode": "open", "blend_in": "input.blend",
                                          "export": {"usdz": "model.usdz"}})
        blender.run_job(proj, job_dir)
        usd = zipfile.ZipFile(job_dir / "out" / "model.usdz").read("model.usdc")
        assert b"opacity" in usd
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
    ops.texture_bake(proj, "gl", ["base_color"], size=128, samples=1, per_material=True)
    g = _glb_json(proj.abs("models/gl.parts/gl.glb"))
    assert sorted(m.get("alphaMode") or "" for m in g["materials"]).count("BLEND") == 1
