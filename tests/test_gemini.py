import base64
import io
import json

import pytest
from PIL import Image

from kiln import gemini
from kiln.util import KilnError


@pytest.fixture
def key(tmp_path, monkeypatch):
    f = tmp_path / "k"
    f.write_bytes("﻿API key: SECRET-KEY-123\r\nName: x\r\n".encode())
    monkeypatch.setenv("KILN_GEMINI_KEY_FILE", str(f))


def _png():
    b = io.BytesIO(); Image.new("RGB", (8, 6), "red").save(b, "PNG"); return base64.b64encode(b.getvalue()).decode()


def test_key_parse(key):
    assert gemini._key() == "SECRET-KEY-123"


def test_image_and_cap(key, tmp_path, monkeypatch):
    seen = {}
    def fake(model, body):
        seen["body"] = body
        return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": _png()}}]}}]}
    monkeypatch.setattr(gemini, "_call", fake)
    (tmp_path / "kiln_config.json").write_text(json.dumps({"gemini_daily_cap": {"image": 2}}))
    r = gemini.generate_image(tmp_path, "a boy", tmp_path / "o" / "a.png", [], "16:9")
    assert r["size"] == [8, 6] and r["usage"]["image"] == {"used": 1, "cap": 2}
    assert seen["body"]["generationConfig"]["imageConfig"]["aspectRatio"] == "16:9"
    gemini.generate_image(tmp_path, "b", tmp_path / "o" / "b.png")
    with pytest.raises(KilnError, match="cap reached"):
        gemini.generate_image(tmp_path, "c", tmp_path / "o" / "c.png")


def test_speech(key, tmp_path, monkeypatch):
    pcm = base64.b64encode(b"\x00\x00" * 24000).decode()
    monkeypatch.setattr(gemini, "_call", lambda m, b: {"candidates": [{"content": {"parts": [
        {"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": pcm}}]}}]})
    r = gemini.generate_speech(tmp_path, "hello", tmp_path / "v.wav")
    assert r["seconds"] == 1.0 and (tmp_path / "v.wav").is_file()


def test_errors_hide_key(key, tmp_path, monkeypatch):
    monkeypatch.setattr(gemini, "_call", lambda m, b: {"candidates": [{"content": {"parts": [{"text": "no"}]}}]})
    with pytest.raises(KilnError) as e:
        gemini.generate_image(tmp_path, "x", tmp_path / "x.png")
    assert "SECRET" not in str(e.value)
