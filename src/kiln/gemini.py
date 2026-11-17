"""Gemini API client (image + speech) with a daily call cap. Key file: $KILN_GEMINI_KEY_FILE or
~/.config/kiln/gemini (first line "API key: <value>" or just the key). The key is only ever sent
as a request header; it is never logged, returned or put in error text."""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import os
import re
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any

from .util import KilnError, read_json, write_json

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
IMAGE_MODEL = "gemini-3.1-flash-image"
TTS_MODEL = "gemini-2.5-flash-preview-tts"
DEFAULT_CAPS = {"image": 30, "tts": 20}  # calls per UTC day
_lock = threading.Lock()


def _key() -> str:
    f = Path(os.environ.get("KILN_GEMINI_KEY_FILE") or Path.home() / ".config" / "kiln" / "gemini")
    if not f.is_file():
        raise KilnError("No Gemini key file (expected ~/.config/kiln/gemini).")
    line = f.read_text(encoding="utf-8-sig").replace("\r", "").split("\n")[0]
    m = re.match(r"\s*[^=:]{0,20}[=:]\s*(.+)", line)
    key = (m.group(1) if m else line).strip().strip("\"'")
    if not key:
        raise KilnError("Gemini key file is empty.")
    return key


def _usage_file(root: Path) -> Path:
    return Path(root) / ".kiln" / "gemini_usage.json"


def _caps(root: Path) -> dict[str, int]:
    caps = dict(DEFAULT_CAPS)
    try:
        caps.update((read_json(Path(root) / "kiln_config.json").get("gemini_daily_cap") or {}))
    except (OSError, ValueError):
        pass
    return caps


def usage(root: Path) -> dict[str, Any]:
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    try:
        u = read_json(_usage_file(root))
    except (OSError, ValueError):
        u = {}
    u = u if u.get("day") == today else {"day": today}
    caps = _caps(root)
    return {"day": today, **{k: {"used": int(u.get(k, 0)), "cap": caps[k]} for k in caps}}


def _spend(root: Path, kind: str) -> None:
    with _lock:
        u = usage(root)
        if u[kind]["used"] >= u[kind]["cap"]:
            raise KilnError(f"Daily Gemini {kind} cap reached ({u[kind]['cap']}). Raise "
                            f"gemini_daily_cap.{kind} in kiln_config.json if Sean agrees.")
        f = _usage_file(root)
        f.parent.mkdir(parents=True, exist_ok=True)
        write_json(f, {"day": u["day"], **{k: v["used"] for k, v in u.items() if k != "day"},
                       kind: u[kind]["used"] + 1})


def _call(model: str, body: dict) -> dict:
    req = urllib.request.Request(API.format(model=model), data=json.dumps(body).encode(),
                                 headers={"x-goog-api-key": _key(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        raise KilnError(f"Gemini API error {e.code}: {msg[:300]}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise KilnError(f"Could not reach the Gemini API: {type(e).__name__}") from None


def _parts(resp: dict) -> list[dict]:
    c = (resp.get("candidates") or [{}])[0]
    if not c.get("content") and resp.get("promptFeedback", {}).get("blockReason"):
        raise KilnError(f"Gemini blocked the prompt: {resp['promptFeedback']['blockReason']}.")
    return (c.get("content") or {}).get("parts") or []


def generate_image(root: Path, prompt: str, out: Path, references: list[Path] | None = None,
                   aspect: str = "1:1", model: str | None = None) -> dict[str, Any]:
    if not prompt or not prompt.strip():
        raise KilnError("prompt is required.")
    parts: list[dict] = [{"text": prompt}]
    for r in (references or [])[:6]:
        parts.append({"inline_data": {"mime_type": "image/png",
                                      "data": base64.b64encode(Path(r).read_bytes()).decode()}})
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": aspect}}}
    _spend(root, "image")
    resp = _call(model or IMAGE_MODEL, body)
    for p in _parts(resp):
        d = p.get("inlineData") or p.get("inline_data")
        if d and d.get("data"):
            from PIL import Image
            im = Image.open(io.BytesIO(base64.b64decode(d["data"])))
            out.parent.mkdir(parents=True, exist_ok=True)
            im.convert("RGBA").save(out)
            return {"path": str(out), "size": list(im.size), "usage": usage(root)}
    txt = " ".join(p.get("text", "") for p in _parts(resp))[:200]
    raise KilnError(f"Gemini returned no image. {txt}".strip())


def generate_speech(root: Path, text: str, out: Path, voice: str = "Kore", style: str = "",
                    model: str | None = None) -> dict[str, Any]:
    if not text or not text.strip():
        raise KilnError("text is required.")
    prompt = f"{style.strip()}: {text}" if style.strip() else text
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
    _spend(root, "tts")
    resp = _call(model or TTS_MODEL, body)
    for p in _parts(resp):
        d = p.get("inlineData") or p.get("inline_data")
        if d and d.get("data"):
            m = re.search(r"rate=(\d+)", d.get("mimeType") or d.get("mime_type") or "")
            rate = int(m.group(1)) if m else 24000
            out.parent.mkdir(parents=True, exist_ok=True)
            pcm = base64.b64decode(d["data"])
            with wave.open(str(out), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
                w.writeframes(pcm)
            return {"path": str(out), "seconds": round(len(pcm) / 2 / rate, 2), "usage": usage(root)}
    raise KilnError("Gemini returned no audio.")
