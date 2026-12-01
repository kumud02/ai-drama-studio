# Known limitations

Engine and quality caveats of this machine's setup. They are limits of the current
adapters, not missing UI: each one names what the app does instead.

- ComfyUI must be running on `ADS_COMFYUI_URL` (default 127.0.0.1:8188) with a usable
  image model. Z-Image Turbo bf16 (11 GB UNET + 7.5 GB text encoder) exceeds this 16 GB
  Mac, so the adapter prefers a checkpoint when one is installed; set
  `ADS_COMFYUI_ENGINE=z-image` to force Z-Image, or `ADS_COMFYUI_CHECKPOINT` to name a
  different checkpoint. Generation is capped at 1280 px on the long side and upscaled
  to the project frame.
- LTX-Video needs the local checkout at `ADS_LTX_ROOT` (default
  `~/AI-Video-Studio/LTX-Video`), its `.venv`, and the 2B distilled checkpoint.
  `scripts/ltx_i2v.py` encodes the prompt with the pipeline's own `encode_prompt()` on
  CPU, then samples on an MPS-only pipeline (no global device monkeypatch). The app runs
  it as a warm `--serve` worker: T5 stays loaded between clips instead of being reloaded,
  and the worker exits after `ADS_LTX_IDLE_SEC` (default 120) with no job, releasing
  ~9.8 GB about two minutes after a clip batch ends (a later clip pays a ~60 s cold
  start). Encoding pads to the prompt's own length (rounded to 8 tokens, capped by
  `ADS_LTX_TEXT_TOKENS`, default 256) and runs under `torch.no_grad()`, replacing
  upstream's fixed 256-token, autograd-tracked encode: 140.6 s → 8.6 s for a 22-token
  prompt in an isolated benchmark, and 131 s → 40 s for the app's 88-token prompt, with
  identical embeddings at the real token positions. The active checkpoint is named in the
  provider list and clip dropdown. A 10 s scene generates 121 frames (~5 s) and is slowed
  to the scene duration. Measured here (16 GB Mac, two back-to-back 10 s clips on one
  worker): 160 s then 154 s, down from 252 s / 190 s. The second clip's encode (79 s) is
  still slower than the first (40 s) because macOS pages part of T5 out during MPS
  sampling to make room for the transformer; that page-in is the remaining encode cost.
- Wan 2.1 is a second, experimental video engine: `ADS_WAN_ROOT` (default
  `~/AI-Video-Studio/Wan2.1`), `ADS_WAN_CHECKPOINT` (default `Wan2.1-T2V-1.3B`) and its
  own Python environment. A folder whose name contains `I2V` receives the approved still
  as the first frame; the 1.3B checkpoint is text-to-video, so it animates the prompt and
  the character description carries identity instead. Each clip runs in a fresh
  subprocess (`scripts/wan_i2v.py`), 5 s at 16 fps, then FFmpeg normalises it to the
  project frame. It is detect-only: without the checkout the provider reports what is
  missing and nothing else changes.
- Lip-sync runs in the app when a Wav2Lip checkout is installed (`~/Wav2Lip` etc. with
  `checkpoints/*.pth`): the lip-sync service mixes the scene's approved line takes (or its
  narration), calls `scripts/wav2lip_run.py`, and registers a `scene_lipsync` asset for
  review. Without a checkout it keeps the manual handoff and the instructions.
- Draw Things has two paths: the image engine runs `draw-things-cli` automatically
  (see the engine table above), while the **Draw Things…** prompt builder records a
  prompt and settings sheet for hand-rendering, and that job stays
  `needs_manual_import` until you import the file.
- Voice-over: VoiceStudio's local backend must be reachable on `127.0.0.1:3900`; the app
  starts it on demand and the first line waits for the model to warm up (~25 s here,
  faster afterwards). Emotion is honest but limited: OmniVoice takes fixed attributes
  (pitch, age, whisper, accent) and inline tags (`[sigh]`, `[laughter]`, `[question-en]`),
  not arbitrary acting directions. Each line is silence-trimmed on generation; trim
  in/out and start time then place it on the scene timeline.
- Subtitles are muxed as a `mov_text` track; this FFmpeg build has no `libass`, so there is
  no burned-in subtitle option yet.
- The music bed is ducked by the foreground track (narration plus scene effects keyed
  together) with `sidechaincompress` at roughly 12 dB with a 20 ms attack and a 400 ms
  release; those values are constants in `assembly_service.py`, not user controls, and
  effects therefore duck the bed too. Scene joins are selectable at render time:
  `cut`, `dissolve`, `fadeblack` or `wipe` (default dissolve in the UI, `cut` for the
  API). A transition chains `xfade` + `acrossfade` in one encode, shortens the film by
  the overlaps, moves subtitle cues to the real scene starts, and adds a short fade in
  and out. The overlap is clamped to 40 % of the shortest scene so it can never swallow
  a shot.
- Music and effects are synthesised mock audio: they prove the mix path end to end, not
  musical quality. Uploads already work for real tracks.
- Story quality depends on the model. `gemma3:4b` degenerated into repeated tokens (Ollama
  repeat-limit abort) and returned `{}` on retry; the app retries once with adjusted
  sampling and explains the failure. A 12B-class model is the realistic minimum for the
  full JSON story.
- A real `gemma4:12b` story has **not** been completed yet — only the mock path is verified
  end to end.
- Jobs are in-memory threads: a restart fails any queued/running job with a clear message.
