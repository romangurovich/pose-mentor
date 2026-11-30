"""Tone down an Orpheus voice: render the coach lines in a few calmer settings, side by side.

Orpheus has no style control, so "calmer" comes from three levers:
  * text: "!" makes it perk up, so the calm variants read "." instead (the UI text is unchanged)
  * temperature: lower sampling temperature = less prosodic variation
  * take selection: render several takes and keep the one with the least pitch movement that Whisper
    still hears correctly

Run (after the setup in orpheus_audition.py; also needs `pip install librosa`):
    ~/.venvs/orpheus/bin/python scripts/tts/orpheus_tone.py --voice zac

Writes data/tts-audition/<voice>-tone/<variant>/<line>.wav, report.json and index.html. The "original"
column is copied from an earlier orpheus_audition.py run if present.
"""

from __future__ import annotations

import argparse
import difflib
import json
import shutil
import sys
import time
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
import torch
from snac import SNAC
from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline

sys.path.insert(0, str(Path(__file__).parent))
from orpheus_audition import ASR_ID, LINES, MATCH_OK, MODEL_ID, SAMPLE_RATE, SNAC_ID, generate_batch, normalise, write_page  # noqa: E402

# (id, temperature) for the calm-text variants
VARIANTS = [("calm-t0.6", 0.6), ("calm-t0.45", 0.45), ("calm-t0.3", 0.3)]


def calm(text: str) -> str:
    return text.replace("!", ".")


def pitch_spread(audio: np.ndarray) -> float:
    """Std-dev of voiced pitch in semitones: how much the intonation swings. Lower = flatter, calmer."""
    if len(audio) < SAMPLE_RATE // 5:
        return float("nan")
    f0, voiced, _ = librosa.pyin(audio, fmin=60, fmax=400, sr=SAMPLE_RATE, frame_length=2048)
    f0 = f0[voiced & ~np.isnan(f0)]
    if f0.size < 5:
        return float("nan")
    st = 12 * np.log2(f0 / np.median(f0))
    return float(np.std(st))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", default="zac")
    ap.add_argument("--takes", type=int, default=4, help="takes per line per variant; the calmest passing one is kept")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--audition", default="data/tts-audition/orpheus", help="earlier full audition, for the 'original' column")
    args = ap.parse_args()

    v = args.voice
    out = Path(f"data/tts-audition/{v}-tone")
    src = Path(args.audition)
    t0 = time.time()

    asr = pipeline("automatic-speech-recognition", model=ASR_ID, device="cuda")

    def heard_score(audio: np.ndarray, text: str) -> tuple[str, float]:
        heard = asr({"raw": audio, "sampling_rate": SAMPLE_RATE})["text"].strip() if len(audio) else ""
        return heard, difflib.SequenceMatcher(None, normalise(text), normalise(heard)).ratio()

    report: dict[str, dict[str, dict]] = {}
    labels: dict[str, tuple[str, str]] = {}

    # the take from the first audition: original text, temperature 0.6, single best take
    prev = json.loads((src / "report.json").read_text()) if (src / "report.json").exists() else {}
    if v in prev:
        (out / "original").mkdir(parents=True, exist_ok=True)
        report["original"] = {}
        for lid, _kind, _text in LINES:
            if (src / v / f"{lid}.wav").exists():
                shutil.copy(src / v / f"{lid}.wav", out / "original" / f"{lid}.wav")
                audio, _ = sf.read(out / "original" / f"{lid}.wav")
                r = dict(prev[v][lid])
                r["spread"] = pitch_spread(audio.astype(np.float32))
                r["note"] = f"Pitch spread {r['spread']:.2f} semitones"
                report["original"][lid] = r
        labels["original"] = ("original", "as auditioned · t 0.6")

    tok = AutoTokenizer.from_pretrained(MODEL_ID)
    model = AutoModelForCausalLM.from_pretrained(MODEL_ID, dtype=torch.bfloat16, device_map="cuda").eval()
    snac = SNAC.from_pretrained(SNAC_ID).eval().to("cuda")
    print(f"models loaded in {time.time() - t0:.1f}s")

    for vid, temp in VARIANTS:
        (out / vid).mkdir(parents=True, exist_ok=True)
        report[vid] = {}
        labels[vid] = (f"calm · t {temp}", f"no “!” · calmest of {args.takes}")
        for lid, _kind, text in LINES:
            t = time.time()
            said = calm(text)
            takes = generate_batch(tok, model, snac, [v] * args.takes, said, args.seed, temp)
            scored = []
            for i, audio in enumerate(takes):
                heard, score = heard_score(audio, text)
                scored.append((score >= MATCH_OK, pitch_spread(audio), score, i, heard, audio))
            # prefer takes Whisper heard correctly, then the flattest intonation, then the best transcript
            ok = [s for s in scored if s[0] and not np.isnan(s[1])]
            best = min(ok, key=lambda s: s[1]) if ok else max(scored, key=lambda s: s[2])
            _, spread, score, i, heard, audio = best
            sf.write(out / vid / f"{lid}.wav", audio, SAMPLE_RATE)
            report[vid][lid] = {
                "heard": heard,
                "score": round(score, 3),
                "seconds": round(len(audio) / SAMPLE_RATE, 2),
                "take": i + 1,
                "spread": spread,
                "note": f"Pitch spread {spread:.2f} semitones, {sum(s[0] for s in scored)}/{len(scored)} takes passed",
            }
            print(f"{vid:11} {lid:13} {len(ok)}/{args.takes} ok, spread {spread:4.2f} st, {time.time() - t:4.1f}s")

    cols = list(report)
    for c in cols:
        vals = [r["spread"] for r in report[c].values() if not np.isnan(r["spread"])]
        name, sub = labels[c]
        labels[c] = (name, f"{sub}<br>avg pitch spread {np.mean(vals):.2f} st")
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    write_page(
        out,
        cols,
        LINES,
        report,
        labels=labels,
        title=f"Orpheus {v}: toning it down",
        intro=(
            "<p>Same voice, calmer settings. The <i>calm</i> columns read the lines with “!” changed to “.”, sample at a lower "
            "temperature, and keep the take with the least pitch movement that Whisper still heard correctly. "
            "<b>Pitch spread</b> (in the column header and each ▶ tooltip) is how far the intonation swings: lower is flatter.</p>"
        ),
    )
    print(f"done in {time.time() - t0:.0f}s -> {out / 'index.html'}")


if __name__ == "__main__":
    main()
