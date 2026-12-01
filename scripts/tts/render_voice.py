"""Record the coach's phrases in a GPU voice on a local GPU: Orpheus 3B (English female, "tara") or Maya1 (English
male, "warm-30s"; see maya_audition.py).

    npm run voices:tara     # or voices:maya
    # = node scripts/tts/voice-lines.ts en female > data/tts/lines-en-female.json
    #   ~/.venvs/orpheus/bin/python scripts/tts/render_voice.py --lines data/tts/lines-en-female.json

Writes voice-recordings/<voice>/<clip id>.mp3 (committed). scripts/build-voices.ts copies them into public/voice
and lists them in the manifest, like the Kokoro and Piper clips it synthesizes itself.

Each line gets a few takes; Whisper (large-v3-turbo) transcribes them and a take only counts if it says
the line word for word (allowing one slip in ten words).

A voice with a reference take (voice-recordings/<voice>/reference.wav; Maya1 voices must have one) must also sound like
the same person: a take only counts if its speaker embedding is close enough to the reference's (speaker.py,
SIM_OK), and of the takes that pass, the most similar is kept. A description-prompted Maya1 voice is sampled afresh
for every generation, so without this its timbre drifts from clip to clip. Without a reference (tara, a fixed
Orpheus speaker), the passing take with the most typical length is kept (so no oddly drawn-out or rushed reading).
Lines with no passing take after the retries get no clip, so the app falls back to the device voice for them
rather than say something wrong. Clips are loudness-matched and saved as MP3.

Incremental: lines that already have a clip are skipped (--force redoes them; --recheck re-transcribes
the existing clips and redoes only those that fail), and clips for lines no longer in the bank are deleted. Setup: see orpheus_audition.py.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from snac import SNAC
from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline

sys.path.insert(0, str(Path(__file__).parent))
from orpheus_audition import SAMPLE_RATE, SNAC_ID  # noqa: E402

# Stricter than the audition's check: a large Whisper (so it doesn't mishear clean speech) and word-level
# matching (a letter-level ratio let one wrong word in a two-word cue through: "Hips back" -> "Hits back").
ASR_ID = "openai/whisper-large-v3-turbo"
MATCH_OK = 0.9
# Speaker similarity (ECAPA cosine) a take needs to the voice's reference take. Chosen from Maya1 "warm-30s" takes
# scored against its reference (120 takes of 40 phrases; docs/voice.md): 93% of them pass,
# every phrase had a passing take, Kokoro am_michael never does (≤ 0.04) and about half the takes of nearby
# descriptions (deeper, younger, raspier) are turned away. Clips under a second (counts, "Slower") embed too noisily
# for the long-clip bar (same-voice takes: median 0.35, as low as 0.08), so they get a lower one.
SIM_OK = 0.40
SIM_OK_SHORT = 0.20
SHORT_SECONDS = 1.0


def engine(name: str):
    """(model id, generate_pairs, default temperature) of a GPU voice engine (`TtsVoice.engine`)"""
    if name == "orpheus":
        import orpheus_audition as m

        return m.MODEL_ID, m.generate_pairs, 0.6
    if name == "maya":
        import maya_audition as m

        return m.MODEL_ID, m.generate_pairs, m.TEMPERATURE
    raise SystemExit(f"{name!r} isn't a recorded voice engine")

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def num_words(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else "-" + ONES[n % 10])
    return str(n)


def speakable(text: str) -> str:
    """What the model reads: words for numbers, commas for dashes, and always closing punctuation
    (very short prompts without it tend to trail off or ramble)."""
    t = re.sub(r"\s*—\s*", ", ", text.strip())
    t = re.sub(r"\b\d{1,2}\b", lambda m: num_words(int(m.group())), t)
    if not re.search(r"[.!?]$", t):
        t += "."
    return t[0].upper() + t[1:]


def normalise(text: str) -> list[str]:
    t = re.sub(r"\b\d{1,2}\b", lambda m: num_words(int(m.group())), text.lower())
    return re.sub(r"[^a-z ]+", " ", t.replace("-", " ").replace("'", "")).split()


def match(said: str, heard: str) -> float:
    """word-level similarity of what the model was asked to say and what Whisper heard"""
    return difflib.SequenceMatcher(None, normalise(said), normalise(heard)).ratio()


def loudness_match(audio: np.ndarray, target_dbfs: float = -20.0, peak: float = 0.89) -> np.ndarray:
    rms = float(np.sqrt(np.mean(audio**2))) if len(audio) else 0.0
    if rms < 1e-6:
        return audio
    out = audio * (10 ** (target_dbfs / 20) / rms)
    top = float(np.max(np.abs(out)))
    return out * (peak / top) if top > peak else out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", required=True, help="JSON from scripts/tts/voice-lines.ts (engine, speaker, phrases and clip ids)")
    ap.add_argument("--out", default=None, help="default voice-recordings/<voice>")
    ap.add_argument("--takes", type=int, default=3)
    ap.add_argument("--rounds", type=int, default=4, help="attempts for lines whose takes all fail the Whisper check")
    ap.add_argument("--batch", type=int, default=12, help="sequences generated together (lines x takes)")
    ap.add_argument("--temperature", type=float, default=None, help="default: the engine's (Orpheus 0.6, Maya1 0.4)")
    ap.add_argument("--sim", type=float, default=SIM_OK, help="speaker similarity a take needs to the reference take")
    ap.add_argument("--sim-short", type=float, default=SIM_OK_SHORT, help=f"the same for takes under {SHORT_SECONDS:g} s")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--force", action="store_true", help="re-render lines that already have a clip")
    ap.add_argument("--recheck", action="store_true", help="re-transcribe existing clips and re-render the ones that fail")
    ap.add_argument("--report", default=None, help="where to write the Whisper report (default data/tts/report-<voice>.json)")
    args = ap.parse_args()

    bank = json.loads(Path(args.lines).read_text())
    speaker: str = bank["speaker"]
    model_id, generate_pairs, temperature = engine(bank.get("engine", "orpheus"))
    temperature = args.temperature if args.temperature is not None else temperature
    ids: dict[str, str] = {l["text"]: l["id"] for l in bank["lines"]}
    lines: list[str] = list(ids)
    out = Path(args.out or f"voice-recordings/{bank['voice']}")
    out.mkdir(parents=True, exist_ok=True)
    report_path = Path(args.report or f"data/tts/report-{bank['voice']}.json")
    report = json.loads(report_path.read_text()) if report_path.exists() else {}
    t0 = time.time()
    asr = pipeline("automatic-speech-recognition", model=ASR_ID, dtype=torch.float16, device="cuda")

    ref_file = out / "reference.wav"
    if bank.get("engine") == "maya" and not ref_file.exists():
        raise SystemExit(f"{ref_file} missing: a Maya1 voice needs a reference take (pick one with maya_audition.py)")
    spk = ref = None
    if ref_file.exists():
        from speaker import Speaker, similarity

        spk = Speaker()
        ref_audio, ref_rate = sf.read(ref_file, dtype="float32")
        ref = spk.embed(ref_audio, ref_rate)
        print(f"speaker check against {ref_file} (similarity >= {args.sim}, {args.sim_short} under {SHORT_SECONDS:g} s)")

    def like(audio: np.ndarray) -> float | None:
        """speaker similarity to the reference take (None: this voice has none; -1 for an empty take)"""
        if ref is None:
            return None
        return similarity(ref, spk.embed(audio, SAMPLE_RATE)) if len(audio) > 2400 else -1.0

    def passes(score: float, sim: float | None, samples: int) -> bool:
        return score >= MATCH_OK and (sim is None or sim >= (args.sim if samples >= SHORT_SECONDS * SAMPLE_RATE else args.sim_short))

    def hear(audio: np.ndarray) -> str:
        if len(audio) <= 2400:
            return ""
        return asr({"raw": audio.astype(np.float32), "sampling_rate": SAMPLE_RATE}, generate_kwargs={"language": "en"})["text"].strip()

    keep: dict[str, str] = {}
    todo: list[str] = []
    for text in lines:
        name = f"{ids[text]}.mp3"
        if not args.force and (out / name).exists():
            if args.recheck:
                audio, _ = sf.read(out / name, dtype="float32")
                heard = hear(audio)
                score = match(speakable(text), heard)
                sim = like(audio)
                ok = passes(score, sim, len(audio))
                report.setdefault(text, {}).update({"heard": heard, "score": round(score, 3), "ok": ok} | ({} if sim is None else {"similarity": round(sim, 3)}))
                if not ok:
                    print(f"recheck failed: {text!r} heard {heard!r} ({score:.2f})" + ("" if sim is None else f", speaker similarity {sim:.2f}"))
                    todo.append(text)
                    continue
            keep[text] = name
        else:
            todo.append(text)
    print(f"{len(lines)} lines: {len(keep)} already rendered, {len(todo)} to do")

    if todo:
        tok = AutoTokenizer.from_pretrained(model_id)
        model = AutoModelForCausalLM.from_pretrained(model_id, dtype=torch.bfloat16, device_map="cuda").eval()
        snac = SNAC.from_pretrained(SNAC_ID).eval().to("cuda")
        print(f"models loaded in {time.time() - t0:.0f}s")

        pending = sorted(todo, key=lambda x: len(speakable(x)))  # similar lengths batch together
        per_batch = max(1, args.batch // args.takes)
        for rnd in range(args.rounds):
            if not pending:
                break
            failed = []
            for b in range(0, len(pending), per_batch):
                group = pending[b : b + per_batch]
                pairs = [(speaker, speakable(text)) for text in group for _ in range(args.takes)]
                t = time.time()
                audios = generate_pairs(tok, model, snac, pairs, args.seed + 1000 * rnd + b, temperature)
                for gi, text in enumerate(group):
                    said = speakable(text)
                    takes = []
                    for audio in audios[gi * args.takes : (gi + 1) * args.takes]:
                        audio = loudness_match(audio)
                        heard = hear(audio)
                        takes.append((match(said, heard), like(audio), len(audio), heard, audio))
                    sims = {} if ref is None else {"similarity": [round(x[1], 3) for x in takes]}
                    ok = [x for x in takes if passes(x[0], x[1], x[2])]
                    if not ok:
                        best = max(takes, key=lambda x: (x[0] >= MATCH_OK, x[1] or 0, x[0]))
                        report[text] = {"said": said, "heard": best[3], "score": round(best[0], 3), "ok": False, "round": rnd + 1} | sims
                        failed.append(text)
                        continue
                    if ref is not None:
                        score, sim, n, heard, audio = max(ok, key=lambda x: x[1])
                    else:
                        median = float(np.median([x[2] for x in ok]))
                        score, sim, n, heard, audio = min(ok, key=lambda x: abs(x[2] - median))
                    name = f"{ids[text]}.mp3"
                    sf.write(out / name, audio, SAMPLE_RATE, format="MP3", subtype="MPEG_LAYER_III")
                    keep[text] = name
                    report[text] = {"said": said, "heard": heard, "score": round(score, 3), "seconds": round(n / SAMPLE_RATE, 2), "ok": True, "round": rnd + 1, "file": name} | sims
                done = len(keep)
                print(f"round {rnd + 1} batch {b // per_batch + 1}: {len(group)} lines in {time.time() - t:4.1f}s ({done}/{len(lines)} rendered)")
            if failed:
                print(f"round {rnd + 1}: {len(failed)} lines failed the Whisper{'' if ref is None else ' or speaker'} check, retrying: {failed}")
            pending = failed

    # drop clips for phrases the coach no longer says
    used = set(keep.values())
    stale = [p for p in out.glob("*.mp3") if p.name not in used]
    for p in stale:
        p.unlink()
    report = {k: v for k, v in report.items() if k in set(lines)}
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    missing = [text for text in lines if text not in keep]
    size = sum(p.stat().st_size for p in out.glob("*.mp3"))
    print(f"done in {time.time() - t0:.0f}s: {len(keep)}/{len(lines)} lines, {size / 1e6:.1f} MB, removed {len(stale)} stale clips")
    if missing:
        print(f"NO CLIP (app will use the device voice): {missing}")


if __name__ == "__main__":
    main()
