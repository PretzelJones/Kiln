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
