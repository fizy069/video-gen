"""Composite the presenter onto a real photo and move both together.

The pan and push-in run after the presenter is overlaid, so the person stays
planted in the scene. This is a camera move on a flat photo, not a walk and
not a new 3D viewpoint.
"""

import json
import subprocess
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

OUTPUT_WIDTH = 1920
OUTPUT_HEIGHT = 1080
FPS = 30
PREVIEW_LABEL = "UNANIMATED PREVIEW"

_FONT_CANDIDATES = (
    Path("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
)


class RenderError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Placement:
    center_x: float
    center_y: float
    height_fraction: float


@dataclass(frozen=True)
class Camera:
    pan_x: float
    pan_y: float
    zoom_start: float
    zoom_end: float


@dataclass(frozen=True)
class KeySettings:
    color: str
    similarity: float
    blend: float


def find_font() -> Path:
    for candidate in _FONT_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise RenderError("DejaVu Sans is required to label unanimated previews.")


def probe(path: Path) -> dict:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_name,codec_type,width,height,duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RenderError(result.stderr[-1500:] or "ffprobe failed")
    return json.loads(result.stdout)


def duration_seconds(path: Path) -> Decimal:
    payload = probe(path)
    raw = (payload.get("format") or {}).get("duration")
    if raw is None:
        raise RenderError(f"No duration found for {path.name}")
    return Decimal(str(raw))


def render_still(
    *,
    photo: Path,
    presenter: Path,
    placement: Placement,
    key: KeySettings,
    destination: Path,
) -> None:
    graph = still_filter(placement, key)
    _run(
        [
            "-i",
            str(photo),
            "-i",
            str(presenter),
            "-filter_complex",
            graph,
            "-map",
            "[vout]",
            "-frames:v",
            "1",
            str(destination),
        ]
    )


def render_unanimated_preview(
    *,
    photo: Path,
    presenter: Path,
    narration: Path,
    placement: Placement,
    camera: Camera,
    key: KeySettings,
    destination: Path,
    font: Path | None = None,
) -> None:
    duration = float(duration_seconds(narration))
    frames = max(1, round(duration * FPS))
    graph = unanimated_filter(placement, camera, key, frames, font or find_font())
    _run(
        [
            "-i",
            str(photo),
            "-i",
            str(presenter),
            "-i",
            str(narration),
            "-filter_complex",
            graph,
            "-map",
            "[vout]",
            "-map",
            "2:a:0",
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(destination),
        ]
    )


def render_performance(
    *,
    photo: Path,
    performance: Path,
    narration: Path,
    placement: Placement,
    camera: Camera,
    key: KeySettings,
    destination: Path,
) -> None:
    """Key the generated performance and composite it.

    Uses the performance's own aligned audio stream when present (preserving exact
    lip-sync lead-in from models like HeyGen Video 1), falling back to the local
    narration WAV for video-only performances.
    """
    narration_dur = float(duration_seconds(narration))
    streams = probe(performance).get("streams", [])
    video = next((stream for stream in streams if stream["codec_type"] == "video"), None)
    perf_audio = next((stream for stream in streams if stream["codec_type"] == "audio"), None)
    if not video:
        raise RenderError("The downloaded performance contains no video stream.")
    perf_video_dur = float(video.get("duration") or duration_seconds(performance))
    if perf_video_dur < narration_dur - 0.5 or perf_video_dur > max(narration_dur, 5.0) + 2.0:
        raise RenderError("The downloaded performance does not match the narration length.")
    if perf_audio is not None:
        perf_audio_dur = float(perf_audio.get("duration") or perf_video_dur)
        duration = min(perf_video_dur, perf_audio_dur)
        audio_map = "1:a:0"
    else:
        duration = narration_dur
        audio_map = "2:a:0"
    frames = max(1, round(duration * FPS))
    graph = performance_filter(placement, camera, key, duration, frames)
    _run(
        [
            "-framerate",
            str(FPS),
            "-i",
            str(photo),
            "-i",
            str(performance),
            "-i",
            str(narration),
            "-filter_complex",
            graph,
            "-map",
            "[vout]",
            "-map",
            audio_map,
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(destination),
        ]
    )


def still_filter(placement: Placement, key: KeySettings) -> str:
    height = _presenter_height(placement)
    return (
        f"{_background()}[bg];"
        f"{_keyed_image(height, key)}[fg];"
        f"{_overlay(placement)}[comp];"
        "[comp]format=rgb24[vout]"
    )


def unanimated_filter(
    placement: Placement,
    camera: Camera,
    key: KeySettings,
    frames: int,
    font: Path,
) -> str:
    height = _presenter_height(placement)
    label = _label(font)
    return (
        f"{_background()}[bg];"
        f"{_keyed_image(height, key)}[fg];"
        f"{_overlay(placement)}[comp];"
        f"[comp]{_zoompan(camera, frames, per_input_frame=False)},{label},format=yuv420p[vout]"
    )


def performance_filter(
    placement: Placement,
    camera: Camera,
    key: KeySettings,
    duration: float,
    frames: int,
) -> str:
    height = _presenter_height(placement)
    return (
        f"{_background()},loop=loop=-1:size=1:start=0,setpts=N/({FPS}*TB)[bg];"
        f"[1:v]fps={FPS},tpad=stop_mode=clone:stop_duration={duration:.3f},"
        f"trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
        f"scale=-2:{height},chromakey={key.color}:{key.similarity}:{key.blend},"
        f"despill=type=green:mix=0.5:expand=0.05,format=rgba,setsar=1[fg];"
        f"{_overlay(placement, shortest=True)}[comp];"
        f"[comp]{_zoompan(camera, frames, per_input_frame=True)},format=yuv420p[vout]"
    )


def _background() -> str:
    return (
        f"[0:v]scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={OUTPUT_WIDTH}:{OUTPUT_HEIGHT},setsar=1"
    )


def _keyed_image(height: int, key: KeySettings) -> str:
    return (
        f"[1:v]scale=-2:{height},chromakey={key.color}:{key.similarity}:{key.blend},"
        "despill=type=green:mix=0.5:expand=0.05,format=rgba,setsar=1"
    )


def _overlay(placement: Placement, shortest: bool = False) -> str:
    shortest_opt = ":shortest=1" if shortest else ""
    return (
        f"[bg][fg]overlay=x='(W*{placement.center_x:.4f})-(w/2)':"
        f"y='(H*{placement.center_y:.4f})-(h/2)':format=auto{shortest_opt}"
    )


def _zoompan(camera: Camera, frames: int, *, per_input_frame: bool) -> str:
    last = max(frames - 1, 1)
    progress = f"on/{last}"
    zoom = f"({camera.zoom_start:.4f}+({camera.zoom_end:.4f}-{camera.zoom_start:.4f})*{progress})"
    x = f"max(0,min(iw-iw/zoom,(iw-iw/zoom)/2+({camera.pan_x:.4f})*iw*{progress}))"
    y = f"max(0,min(ih-ih/zoom,(ih-ih/zoom)/2+({camera.pan_y:.4f})*ih*{progress}))"
    count = 1 if per_input_frame else frames
    return f"zoompan=z='{zoom}':x='{x}':y='{y}':d={count}:s={OUTPUT_WIDTH}x{OUTPUT_HEIGHT}:fps={FPS}"


def _label(font: Path) -> str:
    font_path = str(font).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    return (
        f"drawtext=fontfile='{font_path}':text='{PREVIEW_LABEL}':x=24:y=24:fontsize=36:"
        "fontcolor=white:box=1:boxcolor=black@0.65:boxborderw=12"
    )


def _presenter_height(placement: Placement) -> int:
    height = round(OUTPUT_HEIGHT * placement.height_fraction)
    height -= height % 2
    return max(2, height)


def _run(args: list[str]) -> None:
    destination = Path(args[-1])
    temp = destination.with_name(f"{destination.stem}.part{destination.suffix}")
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-filter_complex_threads",
            "2",
            *args[:-1],
            str(temp),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        temp.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout or "ffmpeg failed").strip()
        raise RenderError(detail[-2000:])
    temp.replace(destination)
