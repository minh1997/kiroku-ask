"""Plan the transcription of audio in which speakers switch between known languages.

Whisper uses ONE language per call and silently drops speech in any other language. So:
  1. cut the audio at pauses into short pieces,
  2. let Whisper guess the language of each piece, choosing only among the given languages,
  3. join neighbouring pieces of the same language into runs, which asr.py transcribes one
     by one, each in its own language.

This handles switches between sentences. A foreign word inside a sentence stays in the
run's language.
"""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Callable

import numpy as np

SAMPLE_RATE = 16000
FRAME = 320                # 20 ms
MIN_PAUSE_FRAMES = 4       # 80 ms of quiet counts as a pause; speakers often switch that fast
MIN_PIECE_SECONDS = 0.5    # shorter pieces (a breath, "uh") join the closest neighbour
MAX_PIECE_SECONDS = 10.0   # longer pieces (no pause, e.g. background music) are cut further
MIN_CONFIDENCE = 0.8       # below this, look at the pieces around it as well
PAD_SECONDS = 0.2

Piece = tuple[float, float]


def load_wav(path: Path) -> np.ndarray:
    """Samples of a 16 kHz mono 16-bit WAV (what asr.extract_audio produces), as int16."""
    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError("Expected a 16 kHz mono 16-bit WAV file")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def to_float(pcm: np.ndarray, start: float, end: float) -> np.ndarray:
    part = pcm[int(start * SAMPLE_RATE):int(end * SAMPLE_RATE)]
    return part.astype(np.float32) / 32768.0


def _loudness(pcm: np.ndarray) -> np.ndarray:
    """Loudness of each 20 ms frame, in dB."""
    n = len(pcm) // FRAME
    out = np.empty(n, dtype=np.float32)
    step = 50_000  # convert in blocks: a 2-hour recording does not fit comfortably as float
    for i in range(0, n, step):
        block = pcm[i * FRAME:min(i + step, n) * FRAME].reshape(-1, FRAME).astype(np.float32)
        out[i:i + step] = 10 * np.log10(np.mean((block / 32768.0) ** 2, axis=1) + 1e-10)
    return out


def split_at_pauses(pcm: np.ndarray) -> list[Piece]:
    """Cut the audio into pieces of speech. Return [(start, end)] in seconds."""
    db = _loudness(pcm)
    if not len(db) or db.max() < -60:
        return []
    speech_level = float(np.percentile(db, 95))
    floor = float(np.percentile(db, 10))
    # A little above the background noise, but always clearly below the speech
    threshold = min(max(floor + 8, speech_level - 35), speech_level - 12)

    regions: list[list[int]] = []
    quiet = MIN_PAUSE_FRAMES
    for i in range(len(db)):
        if db[i] < threshold:
            quiet += 1
            continue
        if not regions or quiet >= MIN_PAUSE_FRAMES:
            regions.append([i, i + 1])
        regions[-1][1] = i + 1
        quiet = 0

    per_sec = SAMPLE_RATE / FRAME
    max_len, min_len = int(MAX_PIECE_SECONDS * per_sec), int(MIN_PIECE_SECONDS * per_sec)
    pieces: list[list[int]] = []
    for a, b in regions:
        while b - a > max_len:
            # no pause: cut at the quietest moment in the second half of the window
            lo = a + max_len // 2
            cut = lo + int(np.argmin(db[lo:a + max_len]))
            pieces.append([a, cut])
            a = cut
        pieces.append([a, b])

    # Attach pieces that are too short to the closer neighbour
    i = 0
    while i < len(pieces) and len(pieces) > 1:
        a, b = pieces[i]
        if b - a >= min_len:
            i += 1
            continue
        before = a - pieces[i - 1][1] if i > 0 else float("inf")
        after = pieces[i + 1][0] - b if i + 1 < len(pieces) else float("inf")
        if before <= after:
            pieces[i - 1][1] = b
            del pieces[i]
        else:
            pieces[i + 1][0] = a
            del pieces[i]
    return [(a / per_sec, b / per_sec) for a, b in pieces]


def plan_runs(
    pcm: np.ndarray, languages: list[str],
    detect: Callable[[np.ndarray], dict[str, float]],
) -> list[tuple[float, float, str]]:
    """Return [(start, end, language)]. detect(samples) gives Whisper's language probabilities."""
    pieces = split_at_pauses(pcm)
    guesses: list[str] = []
    sure: list[bool] = []
    for i, (start, end) in enumerate(pieces, 1):
        probs = detect(to_float(pcm, start, end))
        scores = {lang: probs.get(lang, 0.0) for lang in languages}
        best = max(scores, key=scores.__getitem__)
        guesses.append(best)
        sure.append(scores[best] >= MIN_CONFIDENCE * sum(scores.values()) > 0)
        if i % 50 == 0:
            print(f"  language detected for {i}/{len(pieces)} pieces", flush=True)

    # An unsure piece takes the language around it if both sides agree. At a switch between
    # languages it keeps its own best guess: forcing it into the wrong run would lose its words.
    known = [g if ok else None for g, ok in zip(guesses, sure)]
    for i, g in enumerate(known):
        if g is None:
            before = next((k for k in reversed(known[:i]) if k), None)
            after = next((k for k in known[i + 1:] if k), None)
            around = {k for k in (before, after) if k}
            if len(around) == 1:
                guesses[i] = around.pop()

    runs: list[list] = []
    for (start, end), lang in zip(pieces, guesses):
        if runs and runs[-1][2] == lang:
            runs[-1][1] = end
        else:
            runs.append([start, end, lang])

    # Pad each run a little without reaching into its neighbours
    total_sec = len(pcm) / SAMPLE_RATE
    out = []
    for i, (start, end, lang) in enumerate(runs):
        lo = (runs[i - 1][1] + start) / 2 if i > 0 else 0.0
        hi = (end + runs[i + 1][0]) / 2 if i + 1 < len(runs) else total_sec
        out.append((max(lo, start - PAD_SECONDS), min(hi, end + PAD_SECONDS), lang))
    return out
