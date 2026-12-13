"""Preflight or synthesize reusable Hinglish voice cues. No API calls without --generate."""

import argparse
import base64
import hashlib
import io
import json
import os
import sys
import wave
from pathlib import Path

import httpx
from dotenv import dotenv_values


def unique_cues(pairs):
    cues = {}
    for key, value in pairs:
        if not key.isidentifier() or key in cues or not isinstance(value, str) or not value.strip():
            raise ValueError("Use unique identifier-style cue names and nonempty text values.")
        if len(value) > 2500:
            raise ValueError(f"Split {key}: Sarvam accepts at most 2,500 characters per cue.")
        cues[key] = value
    return cues


def duration(data):
    with wave.open(io.BytesIO(data)) as audio:
        frames = audio.getnframes()
        size = frames * audio.getsampwidth() * audio.getnchannels()
        if not frames or len(audio.readframes(frames)) != size:
            raise ValueError("Empty or truncated WAV. Check the cue before retrying.")
        return frames / audio.getframerate()


def synthesize(payload, key):
    try:
        response = httpx.post(
            "https://api.sarvam.ai/text-to-speech",
            headers={"api-subscription-key": key},
            json=payload,
            timeout=75,
            follow_redirects=False,
        )
    except httpx.RequestError:
        raise SystemExit("Sarvam network error. Check provider usage before retrying.") from None
    if response.status_code != 200:
        raise SystemExit(f"Sarvam HTTP {response.status_code}. Stopped without retrying.")
    try:
        return base64.b64decode(response.json()["audios"][0], validate=True)
    except (ValueError, KeyError, IndexError, TypeError):
        raise SystemExit("Invalid Sarvam response. Check provider usage before retrying.") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script", type=Path, help="JSON object of cue IDs to spoken text")
    parser.add_argument("--only", help="Select a single cue ID for preview")
    parser.add_argument("--speaker", default="ishita_hi_ads")
    parser.add_argument("--pace", type=float, default=0.98)
    parser.add_argument("--generate", action="store_true", help="Submit uncached cues (billable)")
    args = parser.parse_args()
    if not 0.5 <= args.pace <= 2:
        parser.error("--pace must be in the range 0.5–2")
    cues = json.loads(args.script.read_text(encoding="utf-8"), object_pairs_hook=unique_cues)
    if not isinstance(cues, dict) or not cues:
        parser.error("Expected a nonempty JSON object of cue IDs to text.")
    if args.only is not None:
        if args.only not in cues:
            parser.error("Unknown cue ID.")
        cues = {args.only: cues[args.only]}

    folder = args.script.parent / "voice"
    key = None
    characters = 0
    pending = {}
    for cue, text in cues.items():
        payload = {
            "text": text,
            "model": "bulbul:v4-flash",
            "language_code": "hi-IN",
            "speaker": args.speaker,
            "pace": args.pace,
            "temperature": 0.48,
            "speech_sample_rate": 24000,
            "output_audio_codec": "wav",
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        path = folder / f"{digest}.wav"
        if path.exists():
            seconds = duration(path.read_bytes())
            print(f"{cue}: cached {seconds:.3f}s {path}")
            continue
        if path in pending:
            print(f"{cue}: reuses {pending[path]}")
            continue
        characters += len(text)
        if not args.generate:
            pending[path] = cue
            print(f"{cue}: uncached, {len(text)} characters")
            continue
        if key is None:
            key = os.getenv("SARVAM_API_KEY") or dotenv_values(".env", interpolate=False).get(
                "SARVAM_API_KEY"
            )
            if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
                raise SystemExit("Set SARVAM_API_KEY in the environment or the ignored project .env.")
            folder.mkdir(exist_ok=True)
        data = synthesize(payload, key)
        seconds = duration(data)
        with path.open("xb") as output:
            output.write(data)
        print(f"{cue}: generated {seconds:.3f}s {path}", flush=True)
    print(f"{'Submitted' if args.generate else 'Uncached'} characters: {characters}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, wave.Error, EOFError) as exc:
        sys.exit(f"Speech cue error: {exc}")
