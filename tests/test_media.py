import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.narration import KokoroNarrator, write_wav
from app.render import (
    Camera,
    KeySettings,
    Placement,
    duration_seconds,
    probe,
    render_performance,
    render_still,
    render_unanimated_preview,
)


def fake_performance(path, duration):
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=0x00ff00:s=180x240:r=25:d={duration}",
            "-vf",
            "drawbox=x=50:y=60:w=80:h=180:color=red:t=fill",
            "-c:v",
            "libx264",
            str(path),
        ],
        check=True,
    )


def verify_video(path, seconds):
    streams = {s["codec_type"]: s for s in probe(path)["streams"]}
    video = streams["video"]
    assert (video["width"], video["height"], video["codec_name"]) == (1920, 1080, "h264")
    assert streams["audio"]["codec_name"] == "aac"
    for stream in streams.values():
        assert float(stream["duration"]) == pytest.approx(seconds, abs=0.05)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-xerror", "-i", str(path), "-f", "null", "-"], check=True
    )


def test_composite_and_duration(tmp_path):
    photo, portrait, audio = [tmp_path / name for name in ("photo.png", "presenter.png", "voice.wav")]
    Image.new("RGB", (640, 480), "blue").save(photo)
    person = Image.new("RGB", (180, 240), "#00ff00")
    person.paste("red", (50, 60, 130, 240))
    person.save(portrait)
    write_wav(audio, [0.1] * 24000, 24000)
    spec = {"photo": photo, "placement": Placement(0.5, 0.5, 0.6), "key": KeySettings("0x00ff00", 0.15, 0.08)}
    still = tmp_path / "still.png"
    render_still(**spec, presenter=portrait, destination=still)
    with Image.open(still) as result:
        assert result.getpixel((960, 540))[0] > 220
        assert result.getpixel((760, 540))[2] > 220
    spec.update(narration=audio, camera=Camera(0.02, 0, 1, 1.06))
    preview, clip, performance = [tmp_path / name for name in ("preview.mp4", "clip.mp4", "take.mp4")]
    render_unanimated_preview(**spec, presenter=portrait, destination=preview)
    verify_video(preview, 1)
    fake_performance(performance, 1)
    render_performance(**spec, performance=performance, destination=clip)
    verify_video(clip, 1)


def test_real_kokoro_when_installed(tmp_path):
    model, voices = Path("models/kokoro-v1.0.onnx"), Path("models/voices-v1.0.bin")
    if not model.exists() or not voices.exists():
        pytest.skip("Optional Kokoro weights not installed")
    pytest.importorskip("kokoro_onnx")
    audio = tmp_path / "voice.wav"
    KokoroNarrator(model, voices).synthesize("Welcome to the studio.", "af_heart", 1, audio)
    assert duration_seconds(audio) > 0.5
