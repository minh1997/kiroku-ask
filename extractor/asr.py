"""Speech-to-text with faster-whisper, mlx-whisper or Gemini.

Backends are imported lazily, so you only need to install the one you actually use.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

import mixed_language

# Default model per backend.
# PhoWhisper is VinAI's Whisper fine-tuned for Vietnamese; the ct2 build below was converted
# by the community. To convert VinAI's original yourself:
#   ct2-transformers-converter --model vinai/PhoWhisper-large \
#       --output_dir phowhisper-large-ct2 --quantization float16
DEFAULT_MODELS = {
    "faster-whisper": "kiendt/PhoWhisper-large-ct2",
    "mlx-whisper": "mlx-community/whisper-large-v3-mlx",
}


LANGUAGE_NAMES = {"vi": "Vietnamese", "en": "English", "ja": "Japanese"}

# Loaded faster-whisper models, so a long-running service does not reload them per job
_FASTER_WHISPER_MODELS: dict[str, object] = {}


def default_backend() -> str:
    """mlx-whisper on Apple Silicon (Metal), faster-whisper everywhere else (CUDA or CPU)."""
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return "mlx-whisper"
    return "faster-whisper"


def extract_audio(video: Path, out: Path) -> Path:
    """Extract 16 kHz mono audio, the format Whisper expects."""
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)],
        check=True,
    )
    return out


def parse_languages(language: str) -> list[str]:
    """"ja" -> ["ja"]; "ja+en" (speakers switch between both) -> ["ja", "en"]."""
    langs = [x.strip().lower() for x in language.split("+")]
    if not all(re.fullmatch(r"[a-z]{2,3}", x) for x in langs):
        raise ValueError(f"Invalid language: {language!r} (expected e.g. vi, en, ja or ja+en)")
    return list(dict.fromkeys(langs))


def language_names(language: str) -> str:
    """"ja+en" -> "Japanese and English", for prompts."""
    return " and ".join(LANGUAGE_NAMES.get(x, x) for x in parse_languages(language))


def default_model(backend: str, language: str = "vi") -> str | None:
    """Default model of a backend. PhoWhisper only knows Vietnamese, so not for other languages."""
    if backend == "faster-whisper" and parse_languages(language) != ["vi"]:
        return "large-v3"
    return DEFAULT_MODELS.get(backend)


def transcribe(audio: Path, backend: str, model: str | None, language: str = "vi") -> list[dict]:
    """Return [{start, end, text}] in seconds from the start of the file."""
    langs = parse_languages(language)
    model = model or default_model(backend, language)
    if backend == "faster-whisper":
        detect, run = _faster_whisper(model)
    elif backend == "mlx-whisper":
        detect, run = _mlx_whisper(model)
    else:
        raise ValueError(f"Invalid ASR backend: {backend}")

    # Pass samples, not the file name: it spares both backends their own audio decoder
    # (recent PyAV releases break the one in faster-whisper).
    pcm = mixed_language.load_wav(audio)
    if len(langs) == 1:
        return run(mixed_language.to_float(pcm, 0, len(pcm) / mixed_language.SAMPLE_RATE), langs[0])

    runs = mixed_language.plan_runs(pcm, langs, detect)
    print(f"  {len(runs)} stretches of speech in " + "/".join(langs), flush=True)
    out = []
    for i, (start, end, lang) in enumerate(runs, 1):
        for seg in run(mixed_language.to_float(pcm, start, end), lang):
            # Whisper pads clips to 30 s, so its last timestamp can run past the clip
            out.append({
                "start": min(start + seg["start"], end),
                "end": min(start + seg["end"], end),
                "text": seg["text"],
            })
        if i % 5 == 0 or i == len(runs):
            print(f"  transcribed {i}/{len(runs)} stretches, up to {end:.0f}s", flush=True)
    return out


# Each backend returns two functions:
#   detect(samples) -> {language: probability}
#   run(samples, language) -> [{start, end, text}]

def _add_windows_cuda_dlls() -> None:
    """On Windows, let CTranslate2 find cuBLAS/cuDNN installed with pip (nvidia-cublas-cu12,
    nvidia-cudnn-cu12). Those packages put their DLLs in site-packages/nvidia/*/bin, which
    Windows does not search, and CTranslate2 only loads them on the first transcription."""
    if sys.platform != "win32":
        return
    try:
        import nvidia  # type: ignore  # namespace package of the nvidia-*-cu12 wheels
    except ImportError:
        return
    for root in nvidia.__path__:
        for bin_dir in Path(root).glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


def _faster_whisper(model: str):
    _add_windows_cuda_dlls()
    from faster_whisper import WhisperModel  # type: ignore

    m = _FASTER_WHISPER_MODELS.get(model)
    if m is None:
        # CTranslate2 has no Metal backend, so on a Mac this runs on the CPU.
        try:
            m = WhisperModel(model, device="cuda", compute_type="float16")
            # Missing CUDA libraries only show up when the model first runs, not when it
            # loads: run one second of silence now so we can still fall back to the CPU.
            list(m.transcribe(np.zeros(16000, dtype=np.float32), language="en")[0])
            print("ASR: faster-whisper on GPU (float16)")
        except Exception as e:
            print(f"GPU not available ({e}); running on CPU int8, this will be slower.")
            m = WhisperModel(model, device="cpu", compute_type="int8")
        _FASTER_WHISPER_MODELS[model] = m

    def detect(samples) -> dict[str, float]:
        return dict(m.detect_language(audio=samples)[2])

    def run(audio, language: str) -> list[dict]:
        segments, info = m.transcribe(
            audio, language=language, beam_size=5,
            vad_filter=True, condition_on_previous_text=False,
        )
        print(f"  audio length: {info.duration:.0f}s ({language})")
        out = []
        for seg in segments:
            out.append({"start": seg.start, "end": seg.end, "text": seg.text})
            if len(out) % 100 == 0:
                print(f"  transcribed up to {seg.end:.0f}s")
        return out

    return detect, run


def _mlx_whisper(model: str):
    import mlx.core as mx  # type: ignore
    import mlx_whisper  # type: ignore
    from mlx_whisper import audio as mlx_audio  # type: ignore
    from mlx_whisper.transcribe import ModelHolder  # type: ignore

    print(f"ASR: mlx-whisper (Metal, Apple Silicon), model {model}")

    def detect(samples) -> dict[str, float]:
        m = ModelHolder.get_model(model, mx.float16)  # the same cached model transcribe() uses
        mel = mlx_audio.log_mel_spectrogram(
            samples, n_mels=m.dims.n_mels, padding=mlx_audio.N_SAMPLES)
        mel = mlx_audio.pad_or_trim(mel, mlx_audio.N_FRAMES, axis=-2).astype(mx.float16)
        return m.detect_language(mel)[1]

    def run(audio, language: str) -> list[dict]:
        # mlx-whisper caches the loaded model itself. Not conditioning on the previous text
        # avoids the repetition loops Whisper falls into on long recordings.
        result = mlx_whisper.transcribe(
            audio, path_or_hf_repo=model, language=language,
            condition_on_previous_text=False,
        )
        return [
            {"start": seg["start"], "end": seg["end"], "text": seg["text"]}
            for seg in result.get("segments", [])
        ]

    return detect, run


def split_audio(audio: Path, out_dir: Path, chunk_seconds: int, total_seconds: int) -> list[tuple[int, Path]]:
    """Cut audio into chunks to send to Gemini. Return [(start second, file)]."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for i, start in enumerate(range(0, total_seconds, chunk_seconds)):
        f = out_dir / f"chunk_{i:03d}.m4a"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-ss", str(start), "-t", str(chunk_seconds), "-i", str(audio),
             "-vn", "-c:a", "aac", "-b:a", "64k", str(f)],
            check=True,
        )
        out.append((start, f))
    return out
