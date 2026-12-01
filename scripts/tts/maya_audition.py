"""Maya1 (maya-research/maya1, Apache-2.0): a 3.3B Llama that speaks in a voice *described in words*, with its audio
decoded by SNAC 24 kHz exactly like Orpheus. It's the English male coach voice, "warm-30s".

render_voice.py records the coach's phrases with it (`npm run voices:maya`). This file holds what's specific to
Maya1, the voice descriptions and the prompt format, plus an audition:

    ~/.venvs/orpheus/bin/python scripts/tts/maya_audition.py [--voice warm-30s] [--takes 3]

That renders the audition lines in a few takes (one seed each) next to tara's recordings and Kokoro am_michael's
clips for the same phrases, into data/tts-audition/maya/index.html. For each take it also shows how similar its
speaker embedding is to the other takes', to help choose the voice's reference take (see speaker.py). Setup: the
venv from orpheus_audition.py, plus `pip install speechbrain`.
"""

from __future__ import annotations

import argparse
import html
import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from snac import SNAC
from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline

sys.path.insert(0, str(Path(__file__).parent))
from orpheus_audition import SAMPLE_RATE, SNAC_ID, generate_prompts, write_page  # noqa: E402

MODEL_ID = "maya-research/maya1"

# The voices by name (`voice` of the { engine: "maya" } TtsVoice in src/i18n/locales/en.ts). A Maya1 voice *is* its
# description; voice-recordings/maya-<name>/reference.wav keeps re-recordings sounding like the same person.
VOICES = {
    "warm-30s": "Realistic male voice in the 30s age with american accent. Normal pitch, warm timbre, conversational pacing.",
}
TEMPERATURE = 0.4

# Maya1 special tokens (model card). Speech ends with 128258 and its codes start at 128266, as in Orpheus.
SOH, EOH, SOA, BOS, EOT, SOS = 128259, 128260, 128261, 128000, 128009, 128257
PAD = 128263  # Maya1's own pad token (padding with end-of-speech would let the repetition penalty push it down)


def build_prompt(tok, voice: str, text: str) -> torch.Tensor:
    ids = tok(f'<description="{VOICES[voice]}"> {text}', add_special_tokens=False).input_ids
    return torch.tensor([SOH, BOS, *ids, EOT, EOH, SOA, SOS])


def generate_pairs(tok, model, snac, pairs: list[tuple[str, str]], seed: int, temperature: float = TEMPERATURE) -> list[np.ndarray]:
    """Several (voice, text) prompts as one batch (same signature as orpheus_audition.generate_pairs)."""
    prompts = [build_prompt(tok, v, text) for v, text in pairs]
    return generate_prompts(
        model, snac, prompts, seed, pad=PAD, temperature=temperature, top_p=0.9, repetition_penalty=1.1, min_new_tokens=28, max_new_tokens=700
    )


def load(device: str = "cuda"):
    tok = AutoTokenizer.from_pretrained(MODEL_ID)
    model = AutoModelForCausalLM.from_pretrained(MODEL_ID, dtype=torch.bfloat16, device_map=device).eval()
    return tok, model


# --- audition ---------------------------------------------------------------------------------------------------

# Coach phrases exactly as the app says them (src/tts/phrases.ts), so the recorded/built clips can be found by id.
AUDITION: list[tuple[str, str, str]] = [
    ("good-to-go", "info", "I can see everything. You're good to go — start when you're ready."),
    ("count", "count", "7"),
    ("slow-down", "cue", "Slow it down a little"),
    ("better", "praise", "Better — nice control"),
    ("switch", "info", "Great work. Now switch to your left side."),
    ("set-complete", "info", "Set complete. Nice work!"),
]
COMPARE = [("orpheus-tara", "voice-recordings/orpheus-tara", "tara", "Orpheus, recorded (female)"), ("am_michael", "public/voice/am_michael", "am_michael", "Kokoro, the previous male voice")]


def clip_id(voice: str, text: str) -> str:
    """src/tts/hash.ts clipId (cyrb53 over UTF-16 code units, base 36), to find existing clips"""
    s = f"{voice}\0{text}".encode("utf-16-le")
    m = 0xFFFFFFFF
    h1, h2 = 0xDEADBEEF, 0x41C6CE57
    for i in range(0, len(s), 2):
        c = int.from_bytes(s[i : i + 2], "little")
        h1, h2 = ((h1 ^ c) * 2654435761) & m, ((h2 ^ c) * 1597334677) & m
    h1 = (((h1 ^ (h1 >> 16)) * 2246822507) & m) ^ (((h2 ^ (h2 >> 13)) * 3266489909) & m)
    h2 = (((h2 ^ (h2 >> 16)) * 2246822507) & m) ^ (((h1 ^ (h1 >> 13)) * 3266489909) & m)
    n, out = 4294967296 * (2097151 & h2) + h1, ""
    while n:
        n, r = divmod(n, 36)
        out = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + out
    return out or "0"


def main() -> None:
    from render_voice import ASR_ID, MATCH_OK, loudness_match, match, speakable
    from speaker import Speaker, similarity

    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", default="warm-30s", choices=list(VOICES))
    ap.add_argument("--takes", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7, help="take k uses seed + k - 1")
    ap.add_argument("--out", default="data/tts-audition/maya")
    args = ap.parse_args()

    out = Path(args.out)
    t0 = time.time()
    tok, model = load()
    snac = SNAC.from_pretrained(SNAC_ID).eval().to("cuda")
    asr = pipeline("automatic-speech-recognition", model=ASR_ID, dtype=torch.float16, device="cuda")
    spk = Speaker()
    print(f"models loaded in {time.time() - t0:.0f}s, VRAM {torch.cuda.memory_allocated() / 2**30:.1f} GiB")

    report: dict[str, dict[str, dict]] = {}
    emb: dict[tuple[str, str], torch.Tensor] = {}

    def add(col: str, lid: str, text: str, audio: np.ndarray, take: int) -> None:
        audio = loudness_match(audio)
        (out / col).mkdir(parents=True, exist_ok=True)
        sf.write(out / col / f"{lid}.wav", audio, SAMPLE_RATE)
        heard = asr({"raw": audio.astype(np.float32), "sampling_rate": SAMPLE_RATE}, generate_kwargs={"language": "en"})["text"].strip()
        score = match(speakable(text), heard)
        emb[col, lid] = spk.embed(audio, SAMPLE_RATE)
        report.setdefault(col, {})[lid] = {"heard": heard, "score": round(score, 3), "strict_ok": score >= MATCH_OK, "seconds": round(len(audio) / SAMPLE_RATE, 2), "take": take}

    compare = [c for c in COMPARE if all((Path(c[1]) / f"{clip_id(c[0], text)}.mp3").exists() for _, _, text in AUDITION)]
    for col, *_ in sorted(set(COMPARE) - set(compare)):
        print(f"no {col} clips to compare with (no longer built?), leaving that column out")
    for col, src, _, _ in compare:
        for lid, _, text in AUDITION:
            audio, rate = sf.read(Path(src) / f"{clip_id(col, text)}.mp3", dtype="float32")
            if rate != SAMPLE_RATE:
                import librosa

                audio = librosa.resample(audio, orig_sr=rate, target_sr=SAMPLE_RATE)
            add(col, lid, text, audio, 1)

    takes = [f"{args.voice}-{k + 1}" for k in range(args.takes)]
    for k, col in enumerate(takes):
        t = time.time()
        audios = generate_pairs(tok, model, snac, [(args.voice, speakable(text)) for _, _, text in AUDITION], args.seed + k)
        for (lid, _, text), audio in zip(AUDITION, audios):
            add(col, lid, text, audio, k + 1)
        print(f"take {k + 1} (seed {args.seed + k}): {len(AUDITION)} lines in {time.time() - t:.1f}s")

    # How alike the takes sound: for each take, its similarity to every other Maya take (other phrases and other takes)
    # and to am_michael. A good reference take is one the others are all close to.
    maya = [(c, lid) for c in takes for lid, _, _ in AUDITION]
    sims = {f"{c}/{lid}": {f"{c2}/{l2}": round(similarity(emb[c, lid], emb[c2, l2]), 3) for c2, l2 in [*maya, *[(cc, l) for cc, *_ in compare for l, _, _ in AUDITION]] if (c2, l2) != (c, lid)} for c, lid in maya}
    for c, lid in maya:
        row = sims[f"{c}/{lid}"]
        own = [v for k, v in row.items() if k.startswith(args.voice)]
        mich = [v for k, v in row.items() if k.startswith("am_michael")] or [float("nan")]
        r = report[c][lid]
        r.update(sim_median=round(statistics.median(own), 3), sim_min=round(min(own), 3), sim_michael=round(max(mich), 3))
        r["note"] = (
            f"Strict check {'passed' if r['strict_ok'] else 'FAILED'}. Speaker similarity to the other {args.voice} takes: median {r['sim_median']:.2f},"
            f" lowest {r['sim_min']:.2f} (am_michael at most {r['sim_michael']:.2f})"
        )
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (out / "similarity.json").write_text(json.dumps(sims, indent=1), encoding="utf-8")

    rank = sorted(maya, key=lambda x: -report[x[0]][x[1]]["sim_median"])
    texts = {lid: text for lid, _, text in AUDITION}
    table = "".join(
        f"<tr><td>{c.rsplit('-', 1)[1]}</td><td style='text-align:left'>{html.escape(texts[lid])}</td><td>{report[c][lid]['seconds']}s</td>"
        f"<td>{report[c][lid]['sim_median']:.2f}</td><td>{report[c][lid]['sim_min']:.2f}</td><td>{'✓' if report[c][lid]['strict_ok'] else '✗'}</td></tr>"
        for c, lid in rank
    )
    intro = f"""<p><b>{html.escape(args.voice)}</b>: <i>{html.escape(VOICES[args.voice])}</i><br>
Maya1, temperature {TEMPERATURE}, top_p 0.9, repetition penalty 1.1; take k uses seed {args.seed}+k−1. All clips are leveled
to −20 dBFS RMS (tara and the Maya takes as they'd ship; am_michael is normally peak-normalized).</p>
<details><summary>Candidate reference takes, by how similar the other {len(maya) - 1} takes sound to them (ECAPA speaker
embeddings, cosine; am_michael vs. these takes stays below {max(report[c][l]['sim_michael'] for c, l in maya):.2f})</summary>
<table><thead><tr><th>take</th><th>phrase</th><th>length</th><th>median</th><th>lowest</th><th>Whisper</th></tr></thead><tbody>{table}</tbody></table></details>"""
    labels = {col: (name, sub) for col, _, name, sub in compare} | {c: (f"{args.voice} take {k + 1}", f"seed {args.seed + k}") for k, c in enumerate(takes)}
    write_page(out, [c for c, *_ in compare] + takes, AUDITION, report, labels, title=f"Maya1 “{args.voice}”: English male coach voice audition", intro=intro)
    print(f"done in {time.time() - t0:.0f}s -> {out / 'index.html'}")


if __name__ == "__main__":
    main()
