---
name: property-reel
description: Creates vertical property advertisements from supplied footage and a sales brief, or redubs an existing reel with Indian Hinglish narration. Use for real estate walkthroughs, amenity highlights, Sarvam voiceovers, Instagram Reels and WhatsApp MP4 exports.
disable-model-invocation: true
---

# Property reel

Deliver playable videos, not just a plan. Follow the current brief over these defaults.
Never carry forward a previous listing's identity, footage, claims, contacts, or permissions.

## Choose the job

- **New ad:** identify the supplied assets, build the narration and timeline, then render and verify.
- **Voice revision:** keep the existing picture, approved words, music and durations. Follow
  the voice and redub sections below. Don't regenerate a presenter or edit unrelated visuals.
- **Preview only:** stop at the requested sample; don't spend on the rest of the campaign.

Work from the repo root. Use `data/<slug>/` for private working files and `dist/` for named,
versioned deliverables. Keep existing exports intact. Use FFmpeg/FFprobe and Python 3.11–3.13
with the project's dependencies. The studio's landscape preset is not a vertical reel renderer.

## Prepare the edit

1. Extract the approved marketing brand, logo, locality, headline, facts, configuration ranges
   and units, CTA, phone, email, registration ID, exact script, and exclusions. Resolve conflicts
   before publishing. Ask only for missing information that prevents an accurate result.
2. Probe the actual clips and inspect contact sheets at cuts and through pans. Identify each
   clip by content, not filename order. Check signage, phone numbers, watermarks, baked-in
   area labels and end slates. Exclude or fully mask disallowed material throughout transitions.
3. Keep prohibited names and contacts out of copy, overlays, subtitles, maps, editable assets,
   filenames and metadata. Preserve the original logo's aspect ratio. If a required logo is
   missing, label any text-only version as a draft and request the original.
4. Use a 35–50 second social cut by default. If the full approved script needs longer, make
   the full cut at a natural pace. Only make an excerpt cut if shortening is authorized;
   keep approved excerpts in order and identify the shorter cut as abridged.

## Voice

For Mumbai-style Hinglish prefer Sarvam Bulbul v4 Flash, `ishita_hi_ads`, `hi-IN`.
Use Hindi in Devanagari and English in Latin script. Keep approved display copy separate
from pronunciation hints. Spell out numbers, ranges and acronyms for speech as needed
(`ओ सी`, `बी एच के`, `रेरा`). Never change quantities or add sales claims. Group natural
sentences into short cues with stable IDs; reuse the same cues across versions.

Create `data/<slug>/speech.json` as a JSON object. Example format only:

```json
{
  "intro": "पेश है एक premium gated community।",
  "homes": "अपने lifestyle के हिसाब से choose कीजिए two बी एच के या three बी एच के homes।"
}
```

Run [sarvam.py](sarvam.py) from the repo root. Replace `demo` with the actual slug.
The default is a local cost preflight: it lists uncached character counts, not prices.

```sh
tool=.cursor/skills/property-reel/sarvam.py
uv run python "$tool" data/demo/speech.json
uv run python "$tool" data/demo/speech.json --only intro --generate
uv run python "$tool" data/demo/speech.json --generate
```

- `--generate` sends text to Sarvam and can incur charges. Run only with authorization
  for this job. Respect any budget, check current rates if necessary, and avoid blind retries.
  Use `SARVAM_API_KEY` from the environment or the project's ignored `.env`. Never copy
  credentials into commands, logs, scripts, outputs, or chat. No key? Ask for local setup
  or use approved recorded audio; don't silently substitute an English-accent voice.
- Preview the opening before producing the rest. If voice selection is the user's concern,
  provide a dry sample with the locality and acronyms. Pause for approval when requested.
  Keep the same speaker and pace across cues. The helper prints cached WAV paths and durations.
- Use a paid talking avatar only when requested and authorized. Keep any walkthrough inset
  within 10–15% of the frame area, away from important details. Don't claim a voice-only
  render includes a presenter.

## Picture and sound

Create a campaign-specific render script in the working directory using FFmpeg filters
and, where useful, transparent Pillow title layers. Save a cue sheet with source in/out
timestamps, speed, speech start/end, overlay text, and visual transitions. Derive timings
from the actual recorded audio. Preserve separate voice, stereo music/effects, and clean
video masters for revisions.

- Start with a strong property shot and legible hook in the first three seconds. Follow
  with community facts, configurations, connectivity and a clear enquiry card. Use restrained
  motion, high contrast, navy/gold/white unless otherwise branded, and mobile-safe margins.
- Follow specified speeds via `setpts=(PTS-STARTPTS)/speed`, then `fps=30`. For the
  quarter-speed amenities/double-speed tour treatment use `4*(PTS-STARTPTS)` and
  `0.5*(PTS-STARTPTS)` respectively. Preserve transitions; extend with approved shots only.
  Fit without stretching or cropping interiors. Label the actual unit shown when discussing
  other configurations. Explicitly map only the new mix, never the clips' audio.
- Use only verified, licensed landmark imagery or an original schematic labeled
  “Illustrative map • Not to scale”. Use the approved marker, typically `BRAND | LOCALITY`.
  Don't invent routes, exact pins, travel times, nearby facilities or distances.
- Mix a licensed or original instrumental bed under clear speech. Aim around −15 LUFS
  integrated with true peak below −1 dBTP. Hold a fully readable, music-only CTA for
  at least five seconds (prefer eight); make the phone number prominent.
- Export H.264, `yuv420p`, 1080×1920, 30 fps, stereo AAC, `-movflags +faststart`,
  `-map_metadata -1 -map_chapters -1`. For a smaller WhatsApp copy, budget the video
  bitrate from duration and target size, allowing for audio and container overhead.

## Redub without picture loss

Use the existing cue sheet and exact music/effects stem. If only a mixed track exists,
request the clean bed or rebuild it from known sources; don't layer voices. Match each
cue to its window with natural pauses and small pitch-preserving tempo changes. If a
cue still runs long, regenerate that cue at a suitable pace rather than clipping words.
Keep the voice silent over the closing screen. Mux each new mix with its matching master:

```sh
ffmpeg -n -i "$master" -i "$mix" -map 0:v:0 -map 1:a:0 -map_metadata -1 -map_chapters -1 \
  -c:v copy -c:a aac -b:a 192k -movflags +faststart "$new_mp4"
```

## Verify and hand off

Decode each export end to end with `ffmpeg -v error -xerror -i "$new_mp4" -f null -`.
Probe streams, metadata, size and durations. For redubs compare the original and new video
stream hashes using `ffmpeg -v error -i "$file" -map 0:v -c copy -f hash -`.
Review frames throughout, especially cuts, masks and the entire CTA. Compare the rendered
contact details and measurements against the brief. Check narration timing, names, numbers,
and loudness; automated transcription alone cannot certify accent or word-perfect delivery.
Correct any mismatch and recheck. Link the recommended MP4 first, then requested variants
and any voice preview. Disclose missing assets, abridgement, or checks not performed.

## Example requests

- `/property-reel Use these two clips and the attached brief for a premium Hinglish Reel and a small WhatsApp copy.`
- `/property-reel Replace only the voice in these masters. Use Sarvam and send a 10-second sample for approval first.`
