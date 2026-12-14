#!/usr/bin/env python3
"""Spoken language of a file from windows where speech was heard, not from its first 30 seconds.

Whisper's auto-detect looks only at the opening 30 seconds, so a lav that starts on wind or a quiet room comes back as
Korean or Welsh. This scores 30-second windows at the given start times, keeps only the candidate languages, and prints
JSON: {"language", "share", "windows", "votes", "shares"} (share of each candidate, averaged over the windows). Run it with the transcriber's python (it needs mlx_whisper).

usage: detect_language.py FILE --starts 12.5,340,... --languages en,ar,ja [--model mlx-community/whisper-large-v3-mlx]
"""
import argparse, json, subprocess
import numpy as np
import mlx.core as mx
from mlx_whisper.audio import N_FRAMES, SAMPLE_RATE, log_mel_spectrogram, pad_or_trim
from mlx_whisper.transcribe import ModelHolder


def window(path, start, seconds=30):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.2f}", "-t", str(seconds), "-i", path, "-vn", "-ac", "1",
                          "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("file"); ap.add_argument("--starts", required=True)
    ap.add_argument("--languages", required=True); ap.add_argument("--model", default="mlx-community/whisper-large-v3-mlx")
    a = ap.parse_args()
    cands = [x for x in a.languages.split(",") if x]
    model = ModelHolder.get_model(a.model, mx.float16)
    votes = {c: 0 for c in cands}; mass = {c: 0.0 for c in cands}; n = 0
    for s in [float(x) for x in a.starts.split(",") if x]:
        audio = window(a.file, s)
        if len(audio) < SAMPLE_RATE: continue
        mel = pad_or_trim(log_mel_spectrogram(audio, n_mels=model.dims.n_mels), N_FRAMES, axis=-2).astype(mx.float16)
        _, probs = model.detect_language(mel)
        p = {c: float(probs.get(c, 0.0)) for c in cands}; tot = sum(p.values())
        if tot <= 0: continue
        n += 1; best = max(p, key=p.get); votes[best] += 1
        for c in cands: mass[c] += p[c] / tot
    lang = max(mass, key=mass.get) if n else None
    print(json.dumps({"language": lang, "share": round(mass[lang] / n, 3) if n else 0.0, "windows": n, "votes": votes,
                      "shares": {c: round(mass[c] / n, 3) if n else 0.0 for c in cands}}))


if __name__ == "__main__":
    main()
