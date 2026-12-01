"""Speaker similarity: does a take sound like the same person as a reference recording?

A description-prompted voice (Maya1) is sampled afresh for every generation, so its timbre can drift from clip to
clip. render_voice.py compares each take with the voice's reference take (voice-recordings/<voice>/reference.wav)
by the cosine similarity of their ECAPA-TDNN speaker embeddings (speechbrain/spkrec-ecapa-voxceleb, Apache-2.0).
Needs `pip install speechbrain`.
"""

from __future__ import annotations

from pathlib import Path

import librosa
import numpy as np
import torch

ECAPA_ID = "speechbrain/spkrec-ecapa-voxceleb"
ECAPA_RATE = 16_000


class Speaker:
    def __init__(self, device: str = "cuda:0"):
        from speechbrain.inference.speaker import EncoderClassifier

        self.device = device
        self.model = EncoderClassifier.from_hparams(
            source=ECAPA_ID, savedir=str(Path.home() / ".cache" / "speechbrain" / "spkrec-ecapa-voxceleb"), run_opts={"device": device}
        )

    def embed(self, audio: np.ndarray, rate: int) -> torch.Tensor:
        """unit-length speaker embedding of one clip"""
        wav = librosa.resample(np.asarray(audio, dtype=np.float32), orig_sr=rate, target_sr=ECAPA_RATE)
        with torch.inference_mode():
            e = self.model.encode_batch(torch.from_numpy(wav).unsqueeze(0).to(self.device)).squeeze().float().cpu()
        return e / e.norm()


def similarity(a: torch.Tensor, b: torch.Tensor) -> float:
    """cosine similarity of two embeddings from Speaker.embed (1 = same voice)"""
    return float(a @ b)
