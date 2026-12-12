"""Explicit, one-time download of the Kokoro-ONNX v1 model and English voices."""

import hashlib
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
FILES = (
    (
        "KOKORO_MODEL_PATH",
        "kokoro-v1.0.onnx",
        325532387,
        "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    ),
    (
        "KOKORO_VOICES_PATH",
        "voices-v1.0.bin",
        28214398,
        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
    ),
)


def main():
    load_dotenv()
    for key, name, size, expected in FILES:
        path = Path(os.getenv(key, f"models/{name}"))
        if path.exists():
            print(f"Already present: {path}")
            continue
        print(f"Downloading {name} ({size / 1e6:.1f} MB)…", flush=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".part")
        digest = hashlib.sha256()
        with httpx.stream("GET", f"{RELEASE}/{name}", follow_redirects=True, timeout=90) as response:
            response.raise_for_status()
            with temp.open("wb") as target:
                for block in response.iter_bytes():
                    target.write(block)
                    digest.update(block)
        if temp.stat().st_size != size or digest.hexdigest() != expected:
            raise RuntimeError(f"Unexpected download size or checksum for {name}")
        temp.replace(path)
        print(f"{path} SHA256: {digest.hexdigest()}")


if __name__ == "__main__":
    main()
