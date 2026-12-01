# Voice-over

The app speaks with the locally installed **VoiceStudio** app, using its bundled
**OmniVoice** model (600+ languages, Nepali included). Everything stays on this
Mac. Mock silence, macOS `say` and file uploads remain as fallbacks.

## Voices belong to characters

Each character gets one saved VoiceStudio voice, stored in `voice_profiles`
(`project_id`, `character_id`) and reused in every scene and every regeneration.

Two ways to create it, in **Characters → Voice**:

- **Design voice** — a description becomes a VoiceStudio voice. VoiceStudio only
  accepts a fixed attribute vocabulary, so the app maps the prose to it:
  gender, age (`child`, `teenager`, `young adult`, `middle-aged`, `elderly`),
  pitch (`very low`, `low`, `moderate`, `high`, `very high`), accents and
  `whisper`. Example: `female, child, high pitch`.
- **Clone from clip** — upload 6–15 seconds of a voice; VoiceStudio clones it.
  The reference file stays in the project under `voices/`.
- **Use an existing voice** — pick any saved VoiceStudio voice from the list.

A line with no character uses a project narrator voice, created on first use.
If a character has no voice yet, the first line generation designs one from
`voice_notes`, `personality`, `role` and `appearance`.

## Dialogue is voiced line by line

**Scenes → Dialogue voice-over** lists every dialogue line (not the scene as one
blob). Each line gets its own WAV with:

| Control | What it does |
|---|---|
| Emotion | `neutral`, `warm`, `sad`, `happy`, `surprised`, `questioning`, `tense`, `whisper` |
| Speed | 0.5×–2× playback rate passed to the engine |
| Starts | Offset in seconds inside the scene clip |
| Trim in / out | Which part of the generated take is used |

**Regenerate line** (or **Voice all lines**) generates a take and auto-approves
it. Changing emotion or speed takes a new line automatically. Changing
trim/start only updates placement, so it is instant.

On generation the audio is first tightened with FFmpeg `silenceremove`
(−45 dB, 50 ms), then the whole scene is fitted:

- 0.15 s lead-in and 0.15 s tail.
- Gaps are derived from the free time (up to 0.3 s), so the last line ends
  inside the clip.
- If the takes themselves are longer than the clip, the gap goes negative:
  lines overlap rather than being cut off at the scene end.
- A manually set **Starts** value is kept, but clamped so that line still fits.

This layout reruns after every take, trim or delete. Old takes stay on disk as
`ready` (unapproved) versions; only the newest approved take per line is
rendered. Generated scene subtitles are marked `stale` when an offset changes;
hand-edited subtitles are left alone.

## Assembly

For a scene with line takes, `assembly_service.build_voice_track` builds:

```
line[i]: atrim=trim_start:trim_end, asetpts, adelay=offset_ms
all lines: amix (normalize=0) -> apad -> atrim=0:scene_duration
```

That track replaces the scene's whole-scene narration in the segment mix, then
goes through the same loudness normalisation. Scenes with no line takes keep
using the approved `narration` asset. Music ducking and SFX are unchanged.

Subtitles use the same fitted data: each cue starts at the line's offset and
lasts for its trimmed length. Scenes without line takes fall back to an even
split. A hand-edited scene SRT wins over the generated one in both the render
and the whole-story endpoint, shifted onto the project timeline and clipped to
its scene. A film with no dialogue or narration renders without a subtitle
track (FFmpeg rejects an empty SRT file).

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/projects/{id}/voices` | characters, saved profiles, emotion presets, VoiceStudio status and saved voices |
| POST | `/api/projects/{id}/characters/{cid}/voice` | `{mode: "design"|"select", description, voice_id, emotion, speed}` |
| POST | `/api/projects/{id}/characters/{cid}/voice/clone?filename=` | raw audio body → cloned voice |
| DELETE | `/api/projects/{id}/characters/{cid}/voice` | forget the profile (takes remain) |
| POST | `/api/projects/{id}/scenes/{sid}/lines` | `{indexes: []}` (empty = all lines) → background job |
| PATCH | `/api/projects/{id}/scenes/{sid}/lines/{index}` | emotion, speed, offset, trim_start, trim_end |
| DELETE | `/api/projects/{id}/scenes/{sid}/lines/{index}` | remove all takes for that line |

## Limits

- VoiceStudio must be installed; the app starts it on demand and polls
  `127.0.0.1:3900` for up to 45 s. Override with `ADS_VOICESTUDIO_URL` and
  `ADS_VOICESTUDIO_CLI`.
- Cold start is slow (~25 s for the first line on this Mac); later lines are
  much faster.
- Emotion is the engine's, not full acting: fixed attributes plus
  `[sigh]`, `[laughter]`, `[surprise-ah]`, `[question-en]` tags. The tags are
  English-only.
- Language is detected per line (Devanagari → Nepali, Latin → English), so a
  bilingual scene is voiced correctly.
- Overlapping lines (only when the takes exceed the clip) are mixed with
  `amix normalize=0`; the segment's loudness pass catches most peaks, but very
  dense overlaps can still clip a little.
- A take longer than its scene is clamped to the scene; there is no automatic
  time-compression, so trimming is the way to make it fit.
- Cloning relies on VoiceStudio's reference handling and does not pass a
  transcript; short, clean clips work best.
