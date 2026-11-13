import json
from pathlib import Path

import pytest

from kiln import project as pj
from kiln.project import FOLDERS, Project
from kiln.util import CollisionError, KilnError, NameError_, NotFoundError


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("test_game", 2, "db16")
    return p


def gen(p: Project, asset_id="hero", payload=b"PNG-1", **kw):
    args = dict(
        asset_id=asset_id,
        type="sprite",
        spec={"prompt": "a knight", "v": payload.decode()},
        master=payload,
        master_ext=".png",
        preview=b"prev-" + payload,
        preview_ext="png",
        category="character",
        description="the hero",
        seed=42,
        tags=["player"],
        dimensions={"width": 16, "height": 16},
    )
    args.update(kw)
    return p.commit_generation(**args)


def manifest(p: Project) -> dict:
    return json.loads(p.manifest_path.read_text())


# ---- init / style ----------------------------------------------------------

def test_init_creates_layout(proj: Project):
    for f in FOLDERS:
        assert (proj.root / f).is_dir(), f
    m = manifest(proj)
    assert m["project"] == "test_game" and m["assets"] == {}
    style = proj.load_style()
    assert style["version"] == 2 and style["kind"] == "pixel"
    assert style["pixel"]["pixel_scale"] == 2
    assert style["pixel"]["palette"]["name"] == "db16" and len(style["pixel"]["palette"]["colors"]) == 16
    assert style["3d"]["units"] == "meters" and "poly_budgets" in style["3d"]
    assert "loudness_target_lufs" in style["audio"]


def test_init_refuses_existing(proj: Project):
    with pytest.raises(CollisionError):
        Project(proj.root).init("other", 1, "pico8")


def test_init_custom_palette(tmp_path):
    p = Project(tmp_path)
    p.init("g", 1, ["#FF0000", "#00ff00"])
    assert p.load_style()["pixel"]["palette"] == {"name": "custom", "colors": ["#ff0000", "#00ff00"]}


@pytest.mark.parametrize("bad", ["nope", "#fff", ""])
def test_init_bad_palette(tmp_path, bad):
    with pytest.raises(KilnError):
        Project(tmp_path).init("g", 1, bad)
    assert not (tmp_path / "assets.json").exists()


def test_uninitialized_errors(tmp_path):
    p = Project(tmp_path / "empty")
    assert p.status() == {"initialized": False, "root": str(p.root)}
    with pytest.raises(KilnError, match="project_init"):
        p.list_assets()


# ---- naming ----------------------------------------------------------------

@pytest.mark.parametrize("name", ["Hero", "hero-1", "1hero", "hero__x", "hero_", "_hero", "héro", "a b"])
def test_rejects_bad_names(proj, name):
    with pytest.raises(NameError_):
        gen(proj, asset_id=name)
    assert manifest(proj)["assets"] == {}


@pytest.mark.parametrize("name", ["hero", "hero_2", "big_slime_boss", "a1"])
def test_accepts_snake_case(proj, name):
    assert gen(proj, asset_id=name).id == name


def test_rejects_bad_tag(proj):
    with pytest.raises(NameError_):
        gen(proj, tags=["Bad Tag"])


# ---- generation commit ------------------------------------------------------

def test_commit_writes_everything(proj: Project):
    e = gen(proj)
    assert e.current_revision == 1
    assert e.master == "art/sprites/hero.png"
    assert e.source_spec == "art/sprites/hero.spec.json"
    assert e.preview == "previews/hero.png"
    assert proj.abs(e.master).read_bytes() == b"PNG-1"
    assert json.loads(proj.abs(e.source_spec).read_text())["prompt"] == "a knight"
    assert proj.abs(e.preview).read_bytes() == b"prev-PNG-1"

    rdir = proj.root / "history/hero/r001"
    assert (rdir / "master.png").read_bytes() == b"PNG-1"
    assert (rdir / "preview.png").read_bytes() == b"prev-PNG-1"
    assert json.loads((rdir / "spec.json").read_text())["v"] == "PNG-1"
    assert json.loads((rdir / "entry.json").read_text())["revision"] == 1

    m = manifest(proj)["assets"]["hero"]
    for key in ("id", "type", "category", "description", "seed", "source_spec", "master",
                "current_revision", "revisions", "tags", "dimensions", "license", "notes",
                "needs_review"):
        assert key in m, key
    assert m["revisions"][0]["dir"] == "history/hero/r001"
    assert m["needs_review"] is True


def test_commit_from_file_path(proj: Project, tmp_path):
    src = tmp_path / "out.wav"
    src.write_bytes(b"RIFF")
    prev = tmp_path / "wave.png"
    prev.write_bytes(b"img")
    e = proj.commit_generation(asset_id="jump", type="sfx", spec={}, master=src, preview=prev)
    assert e.master == "audio/sfx/jump.wav" and e.preview == "previews/jump.png"


def test_type_folders(proj: Project):
    expected = {
        "sprite": "art/sprites", "tile": "art/tiles", "ui": "art/ui",
        "background": "art/backgrounds", "texture": "textures", "model": "models",
        "sfx": "audio/sfx", "music": "audio/music",
    }
    for t, folder in expected.items():
        e = gen(proj, asset_id=f"a_{t}", type=t)
        assert e.master.startswith(folder + "/")


def test_unknown_type(proj):
    with pytest.raises(KilnError, match="Unknown asset type"):
        gen(proj, type="hologram")


def test_collision_rejected_without_overwrite(proj: Project):
    gen(proj)
    with pytest.raises(CollisionError, match="overwrite"):
        gen(proj, payload=b"PNG-2")
    assert proj.abs("art/sprites/hero.png").read_bytes() == b"PNG-1"
    assert not (proj.root / "history/hero/r002").exists()
    assert len(manifest(proj)["assets"]["hero"]["revisions"]) == 1


def test_overwrite_adds_revision_and_keeps_history(proj: Project):
    first = gen(proj)
    second = gen(proj, payload=b"PNG-2", overwrite=True, description="v2")
    assert second.current_revision == 2
    assert [r["revision"] for r in second.revisions] == [1, 2]
    assert second.created == first.created
    assert proj.abs(second.master).read_bytes() == b"PNG-2"
    assert (proj.root / "history/hero/r001/master.png").read_bytes() == b"PNG-1"
    assert (proj.root / "history/hero/r002/master.png").read_bytes() == b"PNG-2"


def test_overwrite_cannot_change_type(proj):
    gen(proj)
    with pytest.raises(CollisionError, match="is a sprite"):
        gen(proj, type="tile", overwrite=True)


def test_overwrite_on_new_asset_is_fine(proj):
    assert gen(proj, overwrite=True).current_revision == 1


def test_extension_change_removes_stale_live_file(proj: Project):
    gen(proj)
    e = gen(proj, master_ext=".webp", overwrite=True)
    assert e.master == "art/sprites/hero.webp"
    assert not proj.abs("art/sprites/hero.png").exists()
    assert (proj.root / "history/hero/r001/master.png").exists()


def test_orphan_history_dir_not_clobbered(proj: Project):
    gen(proj)
    orphan = proj.root / "history/hero/r002"
    orphan.mkdir()
    (orphan / "master.png").write_bytes(b"ORPHAN")
    e = gen(proj, payload=b"PNG-3", overwrite=True)
    assert e.current_revision == 3
    assert (orphan / "master.png").read_bytes() == b"ORPHAN"


def test_failed_write_leaves_manifest_untouched(proj: Project, monkeypatch):
    gen(proj)
    before = proj.manifest_path.read_text()
    import kiln.project as kp

    real = kp.write_json

    def boom(path, obj):
        if path.name.endswith(".spec.json"):
            raise OSError("disk full")
        return real(path, obj)

    monkeypatch.setattr(kp, "write_json", boom)
    with pytest.raises(OSError):
        gen(proj, payload=b"PNG-2", overwrite=True)
    assert proj.manifest_path.read_text() == before


def test_missing_master_bytes_ext(proj):
    with pytest.raises(KilnError, match="master_ext"):
        gen(proj, master_ext=None)


# ---- revert -----------------------------------------------------------------

def test_revert_restores_files_and_metadata(proj: Project):
    gen(proj, description="v1", tags=["player"], seed=1)
    gen(proj, payload=b"PNG-2", overwrite=True, description="v2", tags=["boss"], seed=2,
        needs_review=False)
    e = proj.revert("hero", "r001")
    assert e.current_revision == 1
    assert (e.description, e.tags, e.seed, e.needs_review) == ("v1", ["player"], 1, True)
    assert proj.abs(e.master).read_bytes() == b"PNG-1"
    assert proj.abs(e.preview).read_bytes() == b"prev-PNG-1"
    assert json.loads(proj.abs(e.source_spec).read_text())["v"] == "PNG-1"
    assert len(e.revisions) == 2  # history kept
    assert manifest(proj)["assets"]["hero"]["current_revision"] == 1


def test_generation_after_revert_gets_new_revision(proj: Project):
    gen(proj)
    gen(proj, payload=b"PNG-2", overwrite=True)
    proj.revert("hero", 1)
    e = gen(proj, payload=b"PNG-3", overwrite=True)
    assert e.current_revision == 3
    assert (proj.root / "history/hero/r002/master.png").read_bytes() == b"PNG-2"


def test_revert_across_extension_change(proj: Project):
    gen(proj)
    gen(proj, master_ext=".webp", overwrite=True)
    e = proj.revert("hero", 1)
    assert e.master == "art/sprites/hero.png"
    assert not proj.abs("art/sprites/hero.webp").exists()


@pytest.mark.parametrize("rev", [1, "1", "r001", "R1"])
def test_revision_formats(proj, rev):
    gen(proj)
    gen(proj, payload=b"PNG-2", overwrite=True)
    assert proj.revert("hero", rev).current_revision == 1


def test_revert_errors(proj: Project):
    gen(proj)
    with pytest.raises(NotFoundError):
        proj.revert("ghost", 1)
    with pytest.raises(NotFoundError, match="r009"):
        proj.revert("hero", 9)
    with pytest.raises(KilnError):
        proj.revert("hero", "latest")
    with pytest.raises(KilnError):
        proj.revert("hero", 0)


def test_revert_missing_history_file(proj: Project):
    gen(proj)
    gen(proj, payload=b"PNG-2", overwrite=True)
    (proj.root / "history/hero/r001/master.png").unlink()
    before = proj.manifest_path.read_text()
    with pytest.raises(KilnError, match="History file missing"):
        proj.revert("hero", 1)
    assert proj.manifest_path.read_text() == before


# ---- list / filter / status ------------------------------------------------

def test_list_and_filter(proj: Project):
    gen(proj, asset_id="hero", tags=["player"], category="character")
    gen(proj, asset_id="slime", tags=["enemy"], category="character", description="green blob")
    gen(proj, asset_id="grass", type="tile", tags=[], category="terrain", needs_review=False)

    ids = lambda f: [e.id for e in proj.list_assets(f)]
    assert ids("") == ["hero", "slime", "grass"]  # sorted by (type, id): sprite < tile
    assert ids("type:tile") == ["grass"]
    assert ids("tag:enemy") == ["slime"]
    assert ids("category:character") == ["hero", "slime"]
    assert ids("needs_review:false") == ["grass"]
    assert ids("blob") == ["slime"]
    assert ids("type:sprite player") == ["hero"]
    assert ids("nothing_matches") == []
    with pytest.raises(KilnError):
        proj.list_assets("color:red")
    with pytest.raises(KilnError):
        proj.list_assets("type:hologram")


def test_status(proj: Project):
    gen(proj)
    gen(proj, payload=b"PNG-2", overwrite=True)
    gen(proj, asset_id="grass", type="tile", needs_review=False)
    s = proj.status()
    assert s["initialized"] and s["asset_count"] == 2
    assert s["by_type"]["sprite"] == 1 and s["by_type"]["tile"] == 1
    assert s["total_revisions"] == 3
    assert s["needs_review"] == ["hero"]
    assert s["missing_files"] == []
    proj.abs("previews/grass.png").unlink()
    assert proj.status()["missing_files"] == ["previews/grass.png"]


def test_manifest_round_trips_across_instances(proj: Project):
    gen(proj)
    again = Project(proj.root)
    assert again.get("hero").current_revision == 1


# ---- parts -------------------------------------------------------------------

def test_parts_snapshot_and_revert(proj: Project):
    e = gen(proj, asset_id="sky", type="background", parts={"far.png": b"F1", "near.png": b"N1"})
    assert e.parts == ["art/backgrounds/sky.parts/far.png", "art/backgrounds/sky.parts/near.png"]
    assert (proj.root / "history/sky/r001/parts/far.png").read_bytes() == b"F1"
    e2 = gen(proj, asset_id="sky", type="background", parts={"only.png": b"O2"}, overwrite=True)
    assert e2.parts == ["art/backgrounds/sky.parts/only.png"]
    assert not proj.abs("art/backgrounds/sky.parts/far.png").exists()
    e3 = proj.revert("sky", 1)
    assert e3.parts == e.parts
    assert proj.abs("art/backgrounds/sky.parts/near.png").read_bytes() == b"N1"
    assert not proj.abs("art/backgrounds/sky.parts/only.png").exists()


def test_bad_part_name(proj):
    with pytest.raises(KilnError, match="part file name"):
        gen(proj, parts={"../evil.png": b"x"})


# ---- review ------------------------------------------------------------------------

def test_review_is_per_revision(proj: Project):
    gen(proj)
    proj.set_review("hero", "approve", "nice", revision=1)
    assert proj.get("hero").needs_review is False
    e = gen(proj, payload=b"PNG-2", overwrite=True)  # new revision needs review again
    assert e.needs_review is True and len(e.reviews) == 1
    with pytest.raises(KilnError, match="current revision is r002"):
        proj.set_review("hero", "approve", revision=1)
    proj.set_review("hero", "redo", "worse")
    assert proj.revert("hero", 1).needs_review is False  # r001 was approved
    assert proj.revert("hero", 2).needs_review is True   # r002 was sent back
    with pytest.raises(KilnError, match="verdict"):
        proj.set_review("hero", "meh")


def test_comment_keeps_review_state(proj: Project):
    gen(proj)
    proj.set_review("hero", "approve")
    proj.set_review("hero", "comment", "maybe brighter later")
    e = proj.get("hero")
    assert e.needs_review is False and e.reviews[-1]["verdict"] == "comment"
    gen(proj, payload=b"PNG-2", overwrite=True)
    assert proj.revert("hero", 1).needs_review is False  # comment doesn't mask the approval


# ---- delete ------------------------------------------------------------------------

def test_delete_moves_history_to_trash(proj: Project):
    gen(proj)
    gen(proj, payload=b"PNG-2", overwrite=True)
    gen(proj, asset_id="hero_alt")
    (proj.root / "previews/hero.anim.gif").write_bytes(b"g")
    (proj.root / "exports/sfx").mkdir(parents=True)
    (proj.root / "exports/sfx/hero.ogg").write_bytes(b"o")
    (proj.root / "exports/hero.png").write_bytes(b"sheet")  # a spritesheet named 'hero': keep
    res = proj.delete("hero")
    assert "hero" not in manifest(proj)["assets"] and "hero_alt" in manifest(proj)["assets"]
    for rel in ("art/sprites/hero.png", "art/sprites/hero.spec.json", "previews/hero.png",
                "previews/hero.anim.gif", "exports/sfx/hero.ogg"):
        assert not proj.abs(rel).exists() and rel in res["files_removed"]
    assert proj.abs("exports/hero.png").exists()
    assert proj.abs("previews/hero_alt.png").exists()  # prefix match must not catch hero_alt
    trash = proj.abs(res["history"])
    assert res["history"].startswith("history/_deleted/hero_")
    assert (trash / "r002/master.png").read_bytes() == b"PNG-2"
    assert (trash / "entry_at_delete.json").is_file()
    assert not proj.history_dir("hero").exists()
    gen(proj)  # the name is free again and starts at r001
    assert proj.get("hero").current_revision == 1


def test_delete_purge_and_errors(proj: Project):
    gen(proj, parts={"a.png": b"A"}, asset_id="bg", type="background")
    res = proj.delete("bg", purge_history=True)
    assert res["history"] == "purged" and not proj.history_dir("bg").exists()
    assert not proj.parts_dir("background", "bg").exists()
    with pytest.raises(NotFoundError):
        proj.delete("bg")


def test_delete_reports_variations(proj: Project):
    gen(proj, asset_id="base")
    proj.commit_generation(asset_id="base_v01", type="sprite", spec={"variation_of": "base"},
                           master=b"m", master_ext=".png", preview=b"p", preview_ext=".png")
    assert proj.delete("base")["variations_left_behind"] == ["base_v01"]
    assert proj.status()["missing_files"] == []


def test_project_resolution_and_shared_styles(tmp_path, monkeypatch):
    monkeypatch.setenv("KILN_ROOT", str(tmp_path / "main"))
    monkeypatch.delenv("KILN_PROJECTS", raising=False)
    monkeypatch.delenv("KILN_STYLES_ROOT", raising=False)
    Project(tmp_path / "main").init("big_game", 1, "pico8")
    Project(tmp_path / "other").init("other", 1, "pico8")
    (tmp_path / "junk").mkdir()  # not a project
    assert set(pj.project_dirs()) == {"main", "other"}
    assert pj.resolve_project(None) == (tmp_path / "main").resolve()
    assert pj.resolve_project("other") == (tmp_path / "other").resolve()
    assert pj.resolve_project("big_game") == (tmp_path / "main").resolve()  # manifest name of default
    with pytest.raises(NotFoundError, match="main, other"):
        pj.resolve_project("../etc")
    # explicit projects root
    monkeypatch.setenv("KILN_PROJECTS", str(tmp_path / "elsewhere"))
    Project(tmp_path / "elsewhere" / "third").init("third", 1, "pico8")
    assert set(pj.project_dirs()) == {"main", "third"}
    # one shared styles library: the default project's styles/
    a, b = Project.named(None), Project.named("third")
    assert a.styles_dir == b.styles_dir == (tmp_path / "main" / "styles").resolve() or \
        a.styles_dir == b.styles_dir == tmp_path.resolve() / "main" / "styles"
    b.set_default_style("pixel_db16")
    assert b._default_style() == "pixel_db16" and b.load_style()["name"] == "pixel_db16"
    with pytest.raises(NotFoundError):
        b.set_default_style("missing")
    monkeypatch.setenv("KILN_STYLES_ROOT", str(tmp_path / "shared"))
    assert Project.named("third").styles_dir == (tmp_path / "shared").resolve()


def test_pull_payload_selects_project(tmp_path, monkeypatch):
    from kiln.export import serve
    monkeypatch.setenv("KILN_ROOT", str(tmp_path / "main"))
    monkeypatch.delenv("KILN_PROJECTS", raising=False)
    d, o = Project(tmp_path / "main"), Project(tmp_path / "other")
    d.init("main", 1, "pico8")
    o.init("other", 1, "pico8")
    import io

    from PIL import Image

    from kiln.export import exporter
    buf = io.BytesIO(); Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(buf, "PNG")
    o.commit_generation(asset_id="blob", type="sprite", spec={}, master=buf.getvalue(), master_ext=".png",
                        preview=buf.getvalue(), preview_ext=".png", dimensions={"width": 4, "height": 4, "frames": 1})
    exporter.export(o, "generic", asset_ids=["blob"])
    rel = next(x["target"] for x in exporter.pull_list(o, "generic"))
    assert serve.for_project(d, None) is d and serve.for_project(d, "main") is d
    assert serve.for_project(d, "other").root == o.root
    assert serve.resolve_file(d, "generic", rel) is None
    assert serve.resolve_file(d, "generic", rel, "other") == (o.root / "exports/generic" / rel).resolve()
    tok = serve.token(d)
    pl = serve.pull_payload(d, "generic", None, "http://h:1", "other")
    assert pl["kiln_project"] == "other" and pl["files"][0]["url"].endswith(f"?token={tok}&project=other")
    assert not (o.root / ".kiln" / "serve_token").exists()
    with pytest.raises(NotFoundError, match="other"):
        serve.pull_payload(d, "generic", None, "http://h:1", "nope")
    assert tok
