import json

import pytest

from kiln.model3d import video
from kiln.project import Project
from kiln.util import KilnError


@pytest.fixture
def proj(tmp_path):
    p = Project(tmp_path / "proj")
    p.init("t", 1, "db16")
    p.commit_generation(asset_id="chest", type="model", spec={"kind": "model", "seed": 1, "category": "prop"},
                        master=b"BLENDER", master_ext=".blend", preview=b"PNG", preview_ext=".png")
    p.commit_generation(asset_id="coin", type="sfx", spec={}, master=b"RIFF", master_ext=".wav",
                        preview=b"PNG", preview_ext=".png")
    return p


def test_video_render_checks_inputs_before_rendering(proj):
    with pytest.raises(KilnError, match="resolution"):
        video.video_render(proj, "chest", "v", "idle", resolution=64)
    with pytest.raises(KilnError, match="not a sound"):
        video.video_render(proj, "chest", "v", "idle", sound="chest")
    with pytest.raises(KilnError, match="expected the animation asset"):
        video.video_render(proj, "chest", "v", "idle", particles="coin")
    with pytest.raises(KilnError, match="ghost"):
        video.video_render(proj, "chest", "v", "idle", clips=["ghost"])
    with pytest.raises(KilnError):
        video.video_render(proj, "ghost", "v", "idle")
