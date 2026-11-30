# Coach voice: Orpheus "tara" (English female)

Most of the coach's natural voices are generated on every build by `scripts/build-voices.ts`: Kokoro-82M or Piper,
running on the CPU (see the README's `src/tts/` section). **English female is the exception.** It's **Orpheus 3B**,
voice *tara* (`unsloth/orpheus-3b-0.1-ft`, Apache 2.0). It was picked by ear over Kokoro's `af_heart` and the other
seven Orpheus voices. Orpheus needs a GPU, so its clips are **recorded once and committed** in
`voice-recordings/orpheus-tara/` instead of being made at build time.

- `Locale.tts` for English female is `{ engine: "orpheus", voice: "tara" }`, so its clip folder is `orpheus-tara`.
- `build-voices.ts` copies the recordings for the current phrases (`src/tts/phrases.ts`) into `public/voice/orpheus-tara/`
  and lists them in the manifest. From there the app plays them exactly like the Kokoro and Piper clips.
- Each file is named by the same clip id the app looks up (`clipId("orpheus-tara", text)`).
- A phrase with no recording falls back to the device voice. `src/tts/recordings.test.ts` fails when that happens,
  and when a recording is left over for a phrase the coach no longer says.

English male stays Kokoro `am_michael`. None of Orpheus's three male voices (leo, dan, zac) fit, even toned down.

## After changing coaching text

The tests will name the phrases that have no recording. On the machine with the GPU, run:

```bash
npm run voices:tara
```

This records only the missing phrases and deletes recordings nothing uses any more. Commit the changes in
`voice-recordings/`.

How a phrase is recorded (`scripts/tts/render_voice.py`):
- Each phrase gets 3 takes. Whisper (`openai/whisper-large-v3-turbo`) transcribes them, and a take only counts if it says
  the phrase word for word (one slip allowed in ten words). Of the passing takes, the one with the most typical length
  is kept. Phrases with no passing take are retried up to 4 rounds.
- `--recheck` re-transcribes the existing recordings and re-records only the ones that fail.
- The check matters. A looser first version let through "Chest up" heard as "Just up" and "Better — no arch" heard as
  "Better than large". The strict pass re-recorded 13 such clips.
- The text Orpheus reads is lightly adapted: numbers become words, dashes become commas, and every phrase ends with
  punctuation (very short prompts otherwise trail off). The text the app shows is unchanged.
- Clips are trimmed, loudness-matched (−20 dBFS RMS) and saved as MP3. The 204 English phrases come to about 2.8 MB.

A full recording takes about 15 minutes on an RTX 5070 Ti (16 GB); the model uses ≈6.5 GB.

## One-time Python setup

```bash
mise install python@3.12 && mise exec python@3.12 -- python -m venv ~/.venvs/orpheus
~/.venvs/orpheus/bin/pip install torch --index-url https://download.pytorch.org/whl/cu128
~/.venvs/orpheus/bin/pip install transformers accelerate snac soundfile librosa
```

The first run downloads Orpheus (≈6.6 GB), the SNAC decoder and Whisper into `~/.cache/huggingface`. RTX 50-series
cards need the CUDA 12.8 PyTorch build shown above. Set `ORPHEUS_PY` to use a different Python.

On a machine with an NVIDIA GPU, `npm install` may fail while `onnxruntime-node` tries to download its CUDA build.
The build only needs the CPU runtime, so install with `ONNXRUNTIME_NODE_INSTALL_CUDA=skip npm install`.

## Auditioning voices

- `scripts/tts/orpheus_audition.py` renders 12 coach lines in all 8 Orpheus voices into a self-contained listening
  page (`data/tts-audition/orpheus/index.html`).
- `scripts/tts/orpheus_tone.py --voice <name>` compares calmer settings for one voice.
- `node scripts/e2e-voice.mjs` (with `npm run dev` running and clips built) runs a real squat video session in
  English with each voice. It checks that the female session plays only tara's clips, the male session only Kokoro's,
  and that neither uses the device voice.
