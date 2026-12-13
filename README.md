# Photo Presenter Studio

A local editor for turning 3–5 location photos and one English script into separate
landscape MP4s. One approved fictional presenter, voice, and motion direction carry
across the project. FFmpeg pans or pushes in on the composite, so the presenter stays
anchored. This is a waist-up presentation, not a walking animation or a 3D camera.

## Start

Use Python 3.11–3.13, [uv](https://docs.astral.sh/uv/), FFmpeg and FFprobe on
`PATH`. FFmpeg needs `libx264`, AAC, `chromakey`, `despill`, `zoompan`, `overlay`
and `drawtext`. Install DejaVu Sans for the preview label.

```sh
uv sync --extra voice
uv run --extra voice python -m app.setup_voice
uv run --extra voice uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [127.0.0.1:8000](http://127.0.0.1:8000). The one-time setup downloads
about 354 MB of [Kokoro ONNX weights and voices](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0)
and checks their SHA-256 digests. Existing files are left alone. Voice generation
then runs on CPU, without an API key. Use `--extra voice` on `uv run` so uv keeps
the optional voice dependencies installed.

To enable paid work, copy [.env.example](.env.example) to `.env`, set
`OPENROUTER_API_KEY`, and restart. Use a dedicated key with a provider spending
limit. The browser never receives the key. Run one server process and one worker
per data directory; this is a local single-user tool, not a public service.

## Produce a batch

1. Click the project name to rename it and set its USD limit, or create a new
   project. Drop in 3–5 JPEG, PNG or WebP photos (20 MB each). Arrange them before
   splitting. Reordering, adding or deleting resets the split. **Replace photo**
   preserves the existing section and speaking performance.
2. Paste the script with at least one sentence per photo. Split it, select a scene,
   and move individual sentences across the breaks. Select one English voice and
   speed. Generate narration, listen to each section, and adjust for 15–30 seconds.
   The app flags durations outside that range; it does not trim or rewrite speech.
3. Describe a fictional adult presenter and non-green clothing. Get a portrait
   quote, approve it, then start generation. Check the cutout on the actual photos
   before approving the portrait. Regenerating the portrait costs extra and resets
   the current video selections. Keep the same approved portrait for all scenes.
4. In **Scene**, drag the presenter or use the sliders. Position the bottom of the
   waist-up crop at or below the frame edge. The canvas is approximate; check the
   FFmpeg cutout and labeled **unanimated** preview with the real narration. Adjust
   the key color, similarity and edge blend if needed. A pan needs zoom headroom.
5. In **Export**, request a quote for just the first clip. Approve and start it
   only when ready. Watch **Final** and check lip sync, face, clothing, hair edges
   and lighting. Reject to keep the batch locked. Fix keying or framing with a
   local re-export first. A **retake** requests a new paid performance.
6. Once the first clip is accepted, review the remaining estimate and start the
   sequential batch. The first clip is already final. Download one 1920×1080,
   30 fps, H.264/AAC MP4 per scene. Review all outputs: generated motion and
   green-screen quality can still vary.

## Costs, data and recovery

- [FLUX.2 Klein 4B](https://openrouter.ai/black-forest-labs/flux.2-klein-4b)
  receives a portrait prompt. [HeyGen Video](https://openrouter.ai/heygen/heygen-video-1)
  (`768p`, `3:4`, explicit 5–30s duration) receives the approved portrait, narration
  and motion prompt so OpenRouter holds only the requested clip length rather than a
  fixed max-duration hold. The real photos stay local. Pricing lookups do not submit
  media. Local previews and re-exports are free of provider charges.
- At $0.05/s, four 20-second performances would cost about $4 plus the portrait.
  The app checks live pricing, rounds audio lengths up to whole seconds, and allows
  up to two megapixels for a per-megapixel portrait estimate. The project budget
  accounts for actual charges, pending jobs and approved reservations. It blocks
  unpriced work and increases above approved estimates. **It cannot guarantee a
  hard billing cap or a refund for rejected takes.** Actual provider charges can
  differ; set a key limit in OpenRouter as well.
- `data/studio.sqlite3` stores projects, approvals and job records. `data/media/`
  contains photos, WAVs, portraits, raw performances, previews and final exports.
  These folders and `models/` are ignored by Git. Keep the data directory in place
  (absolute paths are stored). Removing a scene does not erase cached files.
- The cache uses the portrait and audio bytes, model, resolution and direction.
  Changing the background, placement, key or camera requires only local rendering.
  Changing the voice, script or performance direction may require new generation.
- Restarting resumes polling saved IDs and may continue an already started,
  approved batch. Errors stop the batch. Do not start a second instance. If a
  submission has no confirmed result, open the budget button, verify the charge
  in [OpenRouter activity](https://openrouter.ai/activity), then reconcile it.
  Enter zero only for confirmed unbilled work. This records the cost without
  resubmitting. See [video billing and failure behavior](https://openrouter.ai/docs/api_reference/videos).

## Verify without paid calls

```sh
uv run --extra voice pytest -q
uv run --extra voice ruff check app tests
```

Tests use temporary SQLite projects, synthetic media, a mock HTTP transport and
real FFmpeg/FFprobe. The real Kokoro smoke test skips if its local models are
absent. No test submits a paid request. The first live clip above is the opt-in
visual quality check.
