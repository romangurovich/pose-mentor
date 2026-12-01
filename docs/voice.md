# Coach voice: recorded English voices (Orpheus "tara", Maya1 "warm-30s")

Most of the coach's natural voices are generated on every build by `scripts/build-voices.ts`: Kokoro-82M or Piper,
running on the CPU (see the README's `src/tts/` section). **English is the exception.** Both English voices come from
3B models that need a GPU, so their clips are **recorded once and committed** in `voice-recordings/` instead of being
made at build time:

| | Model | Voice | Licence | Clip folder |
|---|---|---|---|---|
| Female | Orpheus 3B (`unsloth/orpheus-3b-0.1-ft`, a mirror of `canopylabs/orpheus-3b-0.1-ft`) | `tara`, a built-in speaker | Apache-2.0 | `orpheus-tara` |
| Male | Maya1 (`maya-research/maya1`, 3.3B Llama) | `warm-30s`, a voice described in words | Apache-2.0 | `maya-warm-30s` |

Both decode audio with SNAC 24 kHz (`hubertsiuzdak/snac_24khz`, MIT) and were picked by ear. tara won over Kokoro's
`af_heart` and the other seven Orpheus voices. For male, none of Orpheus's male voices (leo, dan, zac) fit, even toned
down, and Maya1 "warm-30s" replaced Kokoro `am_michael` after a side-by-side audition.

- `Locale.tts` for English is `{ engine: "orpheus", voice: "tara" }` and `{ engine: "maya", voice: "warm-30s" }`. The
  clip folder is `<engine>-<voice>` (`voiceKey`); `isRecorded()` in `src/tts/hash.ts` tells these voices apart from the
  synthesized ones.
- `build-voices.ts` copies the recordings for the current phrases (`src/tts/phrases.ts`) into `public/voice/<folder>/`
  and lists them in the manifest. From there the app plays them exactly like the Kokoro and Piper clips.
- Each file is named by the same clip id the app looks up (`clipId("maya-warm-30s", text)`).
- A phrase with no recording falls back to the device voice. `src/tts/recordings.test.ts` fails when that happens,
  and when a recording is left over for a phrase the coach no longer says. For Maya1 voices it also checks that the
  reference take is there.

## The Maya1 voice

A Maya1 voice is a description, not a fixed speaker. `warm-30s` is, verbatim:

> Realistic male voice in the 30s age with american accent. Normal pitch, warm timbre, conversational pacing.

The description lives in one place, `VOICES` in `scripts/tts/maya_audition.py`, keyed by the voice name used in
`Locale.tts`. The prompt follows the model card (`<description="…"> text`, wrapped in Maya1's special tokens). Sampling
uses temperature 0.4, top_p 0.9, repetition penalty 1.1, at least 28 and at most 700 new tokens, and stops at
end-of-speech (128258).

### Keeping it one person: the reference take

Because the voice is only described, Maya1 samples a fresh speaker for every generation, and the timbre can drift
from clip to clip. So every Maya1 voice has a **reference take** committed next to its clips,
`voice-recordings/maya-warm-30s/reference.wav`. It is take 3 (seed 9) of the audition, all six audition phrases joined
(14 s). A whole take gives a steadier speaker embedding than a single phrase.

Each recorded take is compared with it by the cosine similarity of their speaker embeddings (ECAPA-TDNN,
`speechbrain/spkrec-ecapa-voxceleb`, Apache-2.0; `scripts/tts/speaker.py`). The reference does not steer what Maya1
generates. It filters takes, and picks between them:

- A take must pass **both** the Whisper word check and the similarity bar: **0.40**, or **0.20** for clips under one
  second (counts, "Slower"), whose embeddings are too noisy for the higher bar.
- Of the passing takes, the **most similar** one is kept.

The bars were set by scoring 120 fresh `warm-30s` takes of 40 phrases against the reference, plus the same phrases from
Kokoro `am_michael` and from three nearby descriptions standing in for drift (deeper 40s, younger 20s, raspier 30s):

| Takes | ≥ 1 s: median (lowest) | < 1 s: median (lowest) | Pass the bars |
|---|---|---|---|
| warm-30s | 0.57 (0.36) | 0.35 (0.08) | 93 %; every phrase had a passing take |
| nearby descriptions | 0.37–0.46 (0.16) | 0.23–0.29 (0.01) | about half |
| Kokoro am_michael | −0.04 (−0.12) | −0.04 (−0.16) | none |

The bar alone turns away another speaker outright and about half the takes of a near-identical description. Picking the
most similar take does the rest: for 38 of the 40 phrases, the best `warm-30s` take scored higher than every take from
the nearby descriptions. Similarity measures timbre (who is speaking), not delivery. Pacing and energy come from the
description and the sampling settings. Keep the reference unchanged so re-recordings match the committed clips.
`--sim` and `--sim-short` override the bars.

## After changing coaching text

The tests will name the phrases that have no recording. On the machine with the GPU, run:

```bash
npm run voices:tara
```

```bash
npm run voices:maya
```

This records only the missing phrases and deletes recordings nothing uses any more. Commit the changes in
`voice-recordings/`.

How a phrase is recorded (`scripts/tts/render_voice.py`, for both models; `scripts/tts/voice-lines.ts` lists the phrases,
the engine and the clip ids):
- Each phrase gets 3 takes. Whisper (`openai/whisper-large-v3-turbo`) transcribes them, and a take only counts if it says
  the phrase word for word (one slip allowed in ten words). For tara, the passing take with the most typical length is
  kept. For a voice with a reference take (Maya1), the take must also pass the speaker check above, and the most
  similar passing take is kept. Phrases with no passing take are retried up to 4 rounds.
- `--recheck` re-transcribes (and, with a reference, re-compares) the existing recordings and re-records only the ones
  that fail.
- The check matters. A looser first version let through "Chest up" heard as "Just up" and "Better — no arch" heard as
  "Better than large". The strict pass re-recorded 13 such clips.
- The text the model reads is lightly adapted: numbers become words, dashes become commas, and every phrase ends with
  punctuation (very short prompts otherwise trail off). The text the app shows is unchanged.
- Clips are trimmed, loudness-matched (−20 dBFS RMS) and saved as MP3. The 204 English phrases come to about 3 MB per voice
  (tara 2.8 MB, warm-30s 3.3 MB).

Recording times on an RTX 5070 Ti (16 GB):
- tara: about 15 minutes for all phrases; the model uses ≈6.5 GB.
- warm-30s: about 15 minutes for all 204 phrases; Maya1, Whisper and the speaker model together use ≈8 GB. On the first
  recording, 197 phrases passed in the first round and 7 needed one to three more. The kept clips' similarity to the
  reference has a median of 0.64 (lowest 0.41) for clips of a second or more, and 0.36 (lowest 0.20) for the 65 shorter ones.

## One-time Python setup

```bash
mise install python@3.12 && mise exec python@3.12 -- python -m venv ~/.venvs/orpheus
~/.venvs/orpheus/bin/pip install torch --index-url https://download.pytorch.org/whl/cu128
~/.venvs/orpheus/bin/pip install transformers accelerate snac soundfile librosa speechbrain
```

The first run downloads the models into `~/.cache/huggingface`: Orpheus or Maya1 (≈6.6 GB each), the SNAC decoder,
Whisper and, for Maya1, the ECAPA speaker model. RTX 50-series cards need the CUDA 12.8 PyTorch build shown above. Set
`ORPHEUS_PY` to use a different Python.

On a machine with an NVIDIA GPU, `npm install` may fail while `onnxruntime-node` tries to download its CUDA build.
The build only needs the CPU runtime, so install with `ONNXRUNTIME_NODE_INSTALL_CUDA=skip npm install`.

## Auditioning voices

- `scripts/tts/orpheus_audition.py` renders 12 coach lines in all 8 Orpheus voices into a self-contained listening
  page (`data/tts-audition/orpheus/index.html`).
- `scripts/tts/orpheus_tone.py --voice <name>` compares calmer settings for one voice.
- `scripts/tts/maya_audition.py [--voice warm-30s] [--takes 3]` renders six coach lines in a few takes (one seed each)
  next to tara's recordings and Kokoro am_michael's clips (`data/tts-audition/maya/index.html`). It also ranks the takes by
  speaker similarity, to help choose a reference take. To try a new Maya1 voice, add its description to `VOICES`.
- `node scripts/e2e-voice.mjs` (with `npm run dev` running and clips built) runs a real squat video session in
  English with each voice. It checks that the female session plays only tara's clips, the male session only
  warm-30s's, and that neither uses the device voice.
