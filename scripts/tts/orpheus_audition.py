"""Render a voice audition of the English coach lines with Orpheus 3B (local GPU).

Setup (once):
    mise install python@3.12 && mise exec python@3.12 -- python -m venv ~/.venvs/orpheus
    ~/.venvs/orpheus/bin/pip install torch --index-url https://download.pytorch.org/whl/cu128
    ~/.venvs/orpheus/bin/pip install transformers accelerate snac soundfile

Run:
    ~/.venvs/orpheus/bin/python scripts/tts/orpheus_audition.py [--voices tara,leo] [--lines 3]

Writes data/tts-audition/orpheus/<voice>/<line>.wav, report.json (Whisper transcript of each take)
and index.html (a self-contained side-by-side listening page). /data is git-ignored.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import html
import io
import json
import re
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from snac import SNAC
from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline

MODEL_ID = "unsloth/orpheus-3b-0.1-ft"  # ungated mirror of canopylabs/orpheus-3b-0.1-ft
SNAC_ID = "hubertsiuzdak/snac_24khz"
ASR_ID = "openai/whisper-base.en"  # transcribes each take to catch slurred / invented words
MATCH_OK = 0.85  # transcript similarity below this counts as a bad take
SAMPLE_RATE = 24_000

FEMALE = ["tara", "leah", "jess", "mia", "zoe"]
MALE = ["leo", "dan", "zac"]

# Real lines from src/i18n/locales/en.ts (say.*), one or two of each kind the coach speaks.
LINES: list[tuple[str, str, str]] = [
    ("sample", "info", "Hi! I'll watch your form and count your reps."),
    ("good-to-go", "info", "I can see everything. You're good to go, start when you're ready."),
    ("step-back", "info", "Step back so I can see your knees and feet."),
    ("count", "count", "Seven."),
    ("slow-down", "cue", "Slow it down a little."),
    ("lower-slowly", "cue", "Lower slowly, with control."),
    ("almost", "cue", "Almost. A bit further next time."),
    ("better", "praise", "Better, nice control."),
    ("nice-rep", "praise", "Nice rep!"),
    ("hold", "info", "Good. Hold it there."),
    ("switch", "info", "Great work. Now switch to your left side."),
    ("set-complete", "info", "Set complete. Nice work!"),
]

# Orpheus special tokens
START_HUMAN = 128259
END_PROMPT = [128009, 128260, 128261, 128257]  # end of text, end of human, start of AI, start of speech
START_SPEECH = 128257
END_SPEECH = 128258
AUDIO_OFFSET = 128266


def build_prompt(tok, voice: str, text: str) -> torch.Tensor:
    ids = tok(f"{voice}: {text}", return_tensors="pt").input_ids
    return torch.cat([torch.tensor([[START_HUMAN]]), ids, torch.tensor([END_PROMPT])], dim=1)


def tokens_to_audio(snac: SNAC, generated: torch.Tensor) -> np.ndarray:
    row = generated[0].tolist()
    if START_SPEECH in row:
        row = row[len(row) - 1 - row[::-1].index(START_SPEECH) + 1 :]
    row = [t for t in row if t != END_SPEECH and t >= AUDIO_OFFSET]
    codes = [t - AUDIO_OFFSET for t in row]
    codes = codes[: len(codes) // 7 * 7]
    l1, l2, l3 = [], [], []
    for i in range(len(codes) // 7):
        f = codes[7 * i : 7 * i + 7]
        frame = [f[0], f[1] - 4096, f[2] - 2 * 4096, f[3] - 3 * 4096, f[4] - 4 * 4096, f[5] - 5 * 4096, f[6] - 6 * 4096]
        if any(c < 0 or c >= 4096 for c in frame):
            continue  # drop a malformed frame rather than decode garbage
        l1.append(frame[0])
        l2 += [frame[1], frame[4]]
        l3 += [frame[2], frame[3], frame[5], frame[6]]
    if not l1:
        return np.zeros(0, dtype=np.float32)
    dev = next(snac.parameters()).device
    layers = [torch.tensor(x, device=dev).unsqueeze(0) for x in (l1, l2, l3)]
    with torch.inference_mode():
        audio = snac.decode(layers)
    return audio.squeeze().float().cpu().numpy()


def trim(audio: np.ndarray, thresh: float = 0.01, pad_ms: int = 60) -> np.ndarray:
    """Cut leading/trailing near-silence, keeping a short pad so words aren't clipped."""
    loud = np.flatnonzero(np.abs(audio) > thresh)
    if loud.size == 0:
        return audio
    pad = SAMPLE_RATE * pad_ms // 1000
    return audio[max(0, loud[0] - pad) : loud[-1] + pad]


def embed(wav: Path) -> str:
    """The clip as an Ogg Vorbis data URI, so the page is one self-contained file (~2 MB for the full grid)."""
    audio, sr = sf.read(wav)
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="OGG", subtype="VORBIS")
    return "data:audio/ogg;base64," + base64.b64encode(buf.getvalue()).decode()


def write_page(
    out: Path,
    voices: list[str],
    lines: list[tuple[str, str, str]],
    report: dict,
    labels: dict[str, tuple[str, str]] | None = None,
    title: str = "Orpheus 3B: coach voice audition",
    intro: str = "",
) -> None:
    """Listening grid: one row per line, one column per voice (or variant; `labels` maps id -> (name, subtitle))."""
    labels = labels or {v: (v, "female" if v in FEMALE else "male") for v in voices}
    head = "".join(f"<th class='{'f' if v in FEMALE else 'm'}'>{labels[v][0]}<small>{labels[v][1]}</small></th>" for v in voices)

    def cell(v: str, lid: str) -> str:
        r = report.get(v, {}).get(lid)
        if not r:
            return "<td>–</td>"
        flag = "" if r["score"] >= MATCH_OK else " class='bad'"
        extra = f" {r['note']}." if r.get("note") else ""
        tip = html.escape(f"{v}, take {r['take']}, {r['seconds']}s.{extra} Whisper heard: “{r['heard']}”", quote=True)
        return f"<td{flag}><button data-src='{embed(out / v / f'{lid}.wav')}' title='{tip}'>▶</button></td>"

    rows = []
    for lid, kind, text in lines:
        cells = "".join(cell(v, lid) for v in voices)
        rows.append(f"<tr><th scope='row'>{html.escape(text)}<small>{kind}</small></th>{cells}</tr>")
    col_buttons = "".join(f"<td><button class='col' data-voice='{v}'>play all</button></td>" for v in voices)
    out.joinpath("index.html").write_text(
        f"""<!doctype html><meta charset="utf-8"><title>{html.escape(title)} — Pose Mentor</title>
<style>
:root{{color-scheme:light dark;font:15px/1.4 system-ui,sans-serif}}
body{{margin:2rem auto;max-width:1100px;padding:0 1rem}}
table{{border-collapse:collapse;width:100%}}
th,td{{padding:.45rem .5rem;border-bottom:1px solid #8883;text-align:center}}
tbody th{{text-align:left;font-weight:500}}
small{{display:block;opacity:.6;font-weight:400;font-size:.8em}}
thead th.f{{color:#c2410c}} thead th.m{{color:#2563eb}}
button{{font:inherit;cursor:pointer;border:1px solid #8886;border-radius:6px;background:none;padding:.2rem .6rem}}
button.playing{{background:#16a34a;color:#fff;border-color:#16a34a}}
button.col{{font-size:.8em}}
td.bad button{{border-color:#d97706;color:#d97706}}
</style>
<h1>{html.escape(title)}</h1>
{intro}
<p>Each cell is the best of a few takes of one coach line, checked by Whisper; hover a ▶ to see what it heard.
<span style="color:#d97706">Amber</span> cells never matched the text cleanly. <b>play all</b> runs a voice through every line in order.</p>
<table><thead><tr><th></th>{head}</tr></thead><tbody>{''.join(rows)}
<tr><th></th>{col_buttons}</tr></tbody></table>
<script>
const a = new Audio(); let queue = [], btn = null;
const mark = b => {{ btn?.classList.remove('playing'); btn = b; b?.classList.add('playing'); }};
const next = () => {{ const b = queue.shift(); if (!b) return mark(null); mark(b); a.src = b.dataset.src; a.play(); }};
a.onended = () => setTimeout(next, 350);
document.addEventListener('click', e => {{
  const b = e.target.closest('button'); if (!b) return;
  a.pause();
  queue = b.classList.contains('col') ? [...document.querySelectorAll(`button[title^="${{b.dataset.voice}},"]`)] : [b];
  next();
}});
</script>
""",
        encoding="utf-8",
    )


NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve".split()


def normalise(text: str) -> str:
    words = re.sub(r"[^a-z0-9' ]+", " ", text.lower()).split()
    return " ".join(NUMBERS[int(w)] if w.isdigit() and int(w) < len(NUMBERS) else w for w in words)


def generate_batch(tok, model, snac, voices: list[str], text: str, seed: int, temperature: float) -> list[np.ndarray]:
    """One line in several voices at once."""
    return generate_pairs(tok, model, snac, [(v, text) for v in voices], seed, temperature)


def generate_pairs(tok, model, snac, pairs: list[tuple[str, str]], seed: int, temperature: float) -> list[np.ndarray]:
    """Several (voice, text) prompts at once: left-pad them and generate as one batch."""
    prompts = [build_prompt(tok, v, text)[0] for v, text in pairs]
    return generate_prompts(model, snac, prompts, seed, max_new_tokens=1200, temperature=temperature, top_p=0.95, repetition_penalty=1.1)


def generate_prompts(model, snac, prompts: list[torch.Tensor], seed: int, pad: int = END_SPEECH, **sampling) -> list[np.ndarray]:
    """Left-pad token prompts, sample them as one batch and decode each to trimmed audio. Shared with Maya1
    (maya_audition.py), whose output uses the same SNAC codes and special tokens."""
    width = max(len(p) for p in prompts)
    ids = torch.full((len(prompts), width), pad, dtype=torch.long)
    mask = torch.zeros_like(ids)
    for i, p in enumerate(prompts):
        ids[i, width - len(p) :] = p
        mask[i, width - len(p) :] = 1
    torch.manual_seed(seed)
    with torch.inference_mode():
        gen = model.generate(
            input_ids=ids.to("cuda"),
            attention_mask=mask.to("cuda"),
            do_sample=True,
            eos_token_id=END_SPEECH,
            pad_token_id=pad,
            **sampling,
        )
    return [trim(tokens_to_audio(snac, gen[i : i + 1, width:])) for i in range(len(prompts))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--voices", default=",".join(FEMALE + MALE))
    ap.add_argument("--lines", type=int, default=len(LINES), help="only the first N lines (quick test)")
    ap.add_argument("--out", default="data/tts-audition/orpheus")
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--retries", type=int, default=3, help="re-render takes whose Whisper transcript doesn't match")
    args = ap.parse_args()

    voices = [v.strip() for v in args.voices.split(",") if v.strip()]
    lines = LINES[: args.lines]
    out = Path(args.out)

    t0 = time.time()
    tok = AutoTokenizer.from_pretrained(MODEL_ID)
    model = AutoModelForCausalLM.from_pretrained(MODEL_ID, dtype=torch.bfloat16, device_map="cuda").eval()
    snac = SNAC.from_pretrained(SNAC_ID).eval().to("cuda")
    asr = pipeline("automatic-speech-recognition", model=ASR_ID, device="cuda")
    print(f"models loaded in {time.time() - t0:.1f}s, VRAM {torch.cuda.memory_allocated() / 2**30:.1f} GiB")

    report: dict[str, dict[str, dict]] = {}
    for v in voices:
        (out / v).mkdir(parents=True, exist_ok=True)
    for lid, _kind, text in lines:
        pending = list(voices)
        for attempt in range(args.retries + 1):
            t = time.time()
            audios = generate_batch(tok, model, snac, pending, text, args.seed + attempt, args.temperature)
            still_bad = []
            for v, audio in zip(pending, audios):
                heard = asr({"raw": audio, "sampling_rate": SAMPLE_RATE})["text"].strip() if len(audio) else ""
                score = difflib.SequenceMatcher(None, normalise(text), normalise(heard)).ratio()
                prev = report.setdefault(v, {}).get(lid)
                if prev is None or score > prev["score"]:  # keep the best take so far
                    sf.write(out / v / f"{lid}.wav", audio, SAMPLE_RATE)
                    report[v][lid] = {"heard": heard, "score": round(score, 3), "seconds": round(len(audio) / SAMPLE_RATE, 2), "take": attempt + 1}
                if report[v][lid]["score"] < MATCH_OK:
                    still_bad.append(v)
            print(f"{lid:13} take {attempt + 1}: {len(pending)} voices in {time.time() - t:4.1f}s, {len(still_bad)} mismatched {still_bad or ''}")
            pending = still_bad
            if not pending:
                break

    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    write_page(out, voices, lines, report)
    print(f"done in {time.time() - t0:.0f}s -> {out / 'index.html'}")


if __name__ == "__main__":
    main()
