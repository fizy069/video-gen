"""Local Kokoro narration. Tests can substitute their own narrator."""

import array
import wave
from pathlib import Path

from app.errors import StudioError

ENGLISH_VOICES = (
    ("af_heart", "American female, Heart"),
    ("af_bella", "American female, Bella"),
    ("af_sarah", "American female, Sarah"),
    ("af_nicole", "American female, Nicole"),
    ("af_sky", "American female, Sky"),
    ("af_jessica", "American female, Jessica"),
    ("af_kore", "American female, Kore"),
    ("af_nova", "American female, Nova"),
    ("af_river", "American female, River"),
    ("af_alloy", "American female, Alloy"),
    ("af_aoede", "American female, Aoede"),
    ("am_adam", "American male, Adam"),
    ("am_michael", "American male, Michael"),
    ("am_echo", "American male, Echo"),
    ("am_eric", "American male, Eric"),
    ("am_fenrir", "American male, Fenrir"),
    ("am_liam", "American male, Liam"),
    ("am_onyx", "American male, Onyx"),
    ("am_puck", "American male, Puck"),
    ("bf_emma", "British female, Emma"),
    ("bf_isabella", "British female, Isabella"),
    ("bf_alice", "British female, Alice"),
    ("bf_lily", "British female, Lily"),
    ("bm_george", "British male, George"),
    ("bm_lewis", "British male, Lewis"),
    ("bm_daniel", "British male, Daniel"),
    ("bm_fable", "British male, Fable"),
)

VOICE_IDS = {voice_id for voice_id, _label in ENGLISH_VOICES}


def voice_language(voice_id: str) -> str:
    if voice_id.startswith("b"):
        return "en-gb"
    return "en-us"


class KokoroNarrator:
    """Synthesize speech with Kokoro ONNX. The voice files are downloaded separately."""

    def __init__(self, model_path: Path, voices_path: Path):
        self.model_path = model_path
        self.voices_path = voices_path
        self._engine = None

    def synthesize(self, text: str, voice: str, speed: float, destination: Path) -> None:
        if voice not in VOICE_IDS:
            raise StudioError("Choose one of the installed English Kokoro voices.")
        if not self.model_path.is_file() or not self.voices_path.is_file():
            raise StudioError(
                "Kokoro is not installed yet. Download kokoro-v1.0.onnx and voices-v1.0.bin "
                "from the kokoro-onnx v1.0 release, point KOKORO_MODEL_PATH and "
                "KOKORO_VOICES_PATH at them, and install the voice extra with "
                "`uv sync --extra voice`."
            )
        if self._engine is None:
            try:
                from kokoro_onnx import Kokoro
            except ImportError as exc:
                raise StudioError(
                    "The kokoro-onnx package is not installed. Run `uv sync --extra voice`."
                ) from exc
            self._engine = Kokoro(str(self.model_path), str(self.voices_path))
        samples, sample_rate = self._engine.create(
            text,
            voice=voice,
            speed=speed,
            lang=voice_language(voice),
        )
        write_wav(destination, samples, int(sample_rate))


def write_wav(destination: Path, samples, sample_rate: int) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    pcm = array.array(
        "h",
        (int(max(-1.0, min(1.0, float(sample))) * 32767) for sample in samples),
    )
    with wave.open(str(destination), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())
