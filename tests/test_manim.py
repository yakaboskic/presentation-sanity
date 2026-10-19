from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from presentation_sanity import manim_render
from presentation_sanity.manifest import load_manifest

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _clip(path: Path) -> Path:
    """2 s of red, then 0.3 s of blue: a scene whose last animation ends
    without a wait. The frame one second before the end is red."""
    proc = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-filter_complex",
            "color=c=red:s=64x48:r=10:d=2[a];color=c=blue:s=64x48:r=10:d=0.3[b];"
            "[a][b]concat=n=2:v=1:a=0",
            "-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.skip(f"this ffmpeg can't encode webm: {proc.stderr.strip()}")
    return path


def _first_pixel(png: Path) -> tuple[int, int, int]:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(png), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return raw[0], raw[1], raw[2]


@needs_ffmpeg
def test_poster_is_the_last_frame(tmp_path: Path) -> None:
    video = _clip(tmp_path / "scene.webm")
    poster = manim_render.poster_path_for(video)
    assert manim_render._extract_poster(video, poster)
    r, g, b = _first_pixel(poster)
    assert b > 200 and r < 60, f"poster is rgb{(r, g, b)}, not the final blue frame"


def test_a_poster_from_an_older_recipe_is_reextracted(write, monkeypatch) -> None:
    root = write(
        {
            "manifest.yaml": "scenes:\n  intro:\n    source: scenes/intro.py\n    class: Intro\n",
            "scenes/intro.py": "# scene\n",
            "public/manim/intro.webm": "video",
            "public/manim/intro.poster.png": "mid-animation poster",
        }
    )
    manifest = load_manifest(root)
    cache = root / ".cache" / "manim.json"
    cache.parent.mkdir()
    # What v0.4.3 left: the video is current, the poster has no recipe.
    cache.write_text(json.dumps({
        "intro": {
            "hash": manim_render._scene_hash(manifest.scenes["intro"]),
            "output": "public/manim/intro.webm",
            "poster": "public/manim/intro.poster.png",
        }
    }))

    extracted: list[str] = []

    def extract(video: Path, poster: Path, **_: object) -> bool:
        extracted.append(video.name)
        return True

    def render(*_: object, **__: object) -> None:
        raise AssertionError("a cached video was re-rendered")

    monkeypatch.setattr(manim_render, "ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(manim_render, "_extract_poster", extract)
    monkeypatch.setattr(manim_render, "_render_one", render)

    assert manim_render.render_scenes(manifest) == {"intro": "cached"}
    assert extracted == ["intro.webm"]
    entry = json.loads(cache.read_text())["intro"]
    assert entry["poster_recipe"] == manim_render.POSTER_RECIPE

    # Taken with the current recipe: the next build leaves it alone.
    assert manim_render.render_scenes(manifest) == {"intro": "cached"}
    assert extracted == ["intro.webm"]
