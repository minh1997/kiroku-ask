#!/usr/bin/env python3
"""kiroku-ask local service, called by n8n workflows 1 (transcription) and 2 (frames for the scene log).

Runs natively on your machine (not in Docker) so Whisper can use the GPU: Metal on an
Apple Silicon Mac via mlx-whisper, CUDA on an NVIDIA PC via faster-whisper. n8n, inside
Docker, reaches it at http://host.docker.internal:8765.

    python transcribe_server.py                  # backend picked automatically
    python transcribe_server.py --whisper-model mlx-community/whisper-large-v3-turbo

API (JSON):
    GET  /health      -> {"status": "ok", "backend": ..., "model": ..., "queued": n}
    POST /jobs        {"source": "<YouTube URL or file path>", "language": "vi" | "en" | "ja" | "ja+en"}
                      -> 202 {"job_id": ..., "status": "queued"}
    POST /jobs        {"task": "visual", "source": ..., "title": ..., "detail": "high" | "low",
                       "vision": "gateway" | "local"}
                      scene log from still frames, see vision.py ("vision" picks the model:
                      gateway or local = LM Studio; default gateway; used by ingest_video.py); the
                      job result has "scenes", "links" and "vision_model" instead of "content" and "lang"
    POST /jobs        {"task": "frames", "source": ..., "title": ..., "detail": "high" | "low"}
                      only picks the frames, for workflow 2 (an n8n AI agent describes them); the
                      job result has "batches": [{"index", "start", "end", "frames": [second, ...]}]
    GET  /jobs/<id>/frames/<second>.jpg   one frame of a finished "frames" job
    DELETE /jobs/<id>/frames              delete that job's frames (workflow 2 does it at the end)
    GET  /jobs/<id>   -> {"job_id", "status": queued|active|completed|failed, "error",
                          "lang", "content": [{"text", "offset", "duration"}], "video": {...}}

"content" uses the same shape as the Supadata transcript API (offset/duration in
milliseconds), so the workflow handles both sources with the same code. Jobs run one at a
time (a single GPU) and live in memory: restarting the service forgets them. Finished transcripts
are also kept on disk, so running a workflow again after a later step failed (a rate limit
while summarizing, say) does not transcribe again. Delete the folder to start afresh.
Frames of "frames" jobs are deleted when the workflow is done with them, when the job is
forgotten, and when the service starts.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import asr
import download
import util
import vision

KEEP_FINISHED_JOBS = 50

CACHE_DIR = Path(os.environ.get("KIROKU_CACHE_DIR") or "~/.cache/kiroku-ask/transcripts").expanduser()
CACHE_VERSION = 1  # raise it when a code change makes old transcripts obsolete
FRAMES_DIR = Path(os.environ.get("KIROKU_FRAMES_DIR") or "~/.cache/kiroku-ask/frames").expanduser()
TASKS = ("transcribe", "visual", "frames")


def frames_dir(job_id: str) -> Path:
    return FRAMES_DIR / job_id


class JobStore:
    def __init__(self) -> None:
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.queue: queue.Queue[str] = queue.Queue()

    def add(self, source: str, **fields) -> dict:
        job = {
            "job_id": uuid.uuid4().hex,
            "status": "queued",
            "source": source,
            **fields,
            "created_at": time.time(),
            "error": None,
        }
        with self.lock:
            self.jobs[job["job_id"]] = job
            self._prune()
        self.queue.put(job["job_id"])
        return job

    def get(self, job_id: str) -> dict | None:
        with self.lock:
            job = self.jobs.get(job_id)
            return dict(job) if job else None

    def update(self, job_id: str, **fields) -> None:
        with self.lock:
            self.jobs[job_id].update(fields)

    def queued(self) -> int:
        with self.lock:
            return sum(1 for j in self.jobs.values() if j["status"] in ("queued", "active"))

    def _prune(self) -> None:
        finished = sorted(
            (j for j in self.jobs.values() if j["status"] in ("completed", "failed")),
            key=lambda j: j["created_at"],
        )
        for j in finished[:-KEEP_FINISHED_JOBS]:
            del self.jobs[j["job_id"]]
            shutil.rmtree(frames_dir(j["job_id"]), ignore_errors=True)


def resolve_source(source: str) -> tuple[str, str]:
    """Validate a job's source. Return ("youtube", url) or ("file", absolute path).

    Raises ValueError with a message meant for the n8n user.
    """
    source = source.strip()
    if re.match(r"^https?://", source, re.I):
        vid = download.youtube_id(source)
        if not vid:
            raise ValueError("Only YouTube links or file paths on this machine are supported: " + source)
        return "youtube", f"https://www.youtube.com/watch?v={vid}"
    path = Path(source).expanduser()
    if not path.is_absolute():
        raise ValueError(f"Use an absolute file path (e.g. ~/Movies/video.mp4), got: {source}")
    if not path.is_file():
        raise ValueError(f"File not found on the machine running the transcription service: {path}")
    return "file", str(path.resolve())


def cache_file(kind: str, source: str, language: str, backend: str, model: str | None) -> Path:
    """Where the transcript of this source, made with these settings, is kept."""
    parts = [CACHE_VERSION, kind, source, "+".join(asr.parse_languages(language)),
             backend, model or asr.default_model(backend, language)]
    if kind == "file":  # a changed file is a different recording
        st = Path(source).stat()
        parts += [st.st_size, st.st_mtime_ns]
    return CACHE_DIR / (hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32] + ".json")


def read_cache(path: Path) -> dict | None:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if result["content"] and result["video"]["video_id"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_cache(path: Path, result: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:  # the cache is a convenience: never fail a job over it
        print(f"  ! could not save the transcript to {path}: {e}", flush=True)


def run_job(job: dict, backend: str, model: str | None) -> dict:
    """Download (if needed), extract audio, transcribe. Return the job result fields."""
    kind, source = resolve_source(job["source"])
    cached = cache_file(kind, source, job["language"], backend, model)
    result = read_cache(cached)
    if result:
        print(f"[{job['job_id'][:8]}] already transcribed, using {cached}", flush=True)
        return result

    with tempfile.TemporaryDirectory(prefix="kiroku_") as tmp:
        tmp_dir = Path(tmp)
        if kind == "youtube":
            print(f"[{job['job_id'][:8]}] downloading audio: {source}", flush=True)
            media, video = download.fetch_audio(source, tmp_dir)
            video.update({"source": "youtube", "file_path": None})
        else:
            media = Path(source)
            mtime = dt.datetime.fromtimestamp(media.stat().st_mtime)
            video = {
                "video_id": util.make_video_id(media),
                "url": None,
                "title": media.stem,
                "started_at": None,
                "upload_date": mtime.strftime("%Y-%m-%d"),
                "duration_seconds": None,
                "source": "file",
                "file_path": source,
            }

        if not video.get("duration_seconds"):
            video["duration_seconds"] = util.probe_duration(media)

        print(f"[{job['job_id'][:8]}] transcribing {video['duration_seconds']}s with {backend}", flush=True)
        wav = asr.extract_audio(media, tmp_dir / "audio.wav")
        segments = asr.transcribe(wav, backend, model, job["language"])

    content = []
    for seg in segments:
        text = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
        if not text:
            continue
        start = float(seg.get("start") or 0)
        end = float(seg.get("end") or start)
        content.append({
            "text": text,
            "offset": int(round(start * 1000)),
            "duration": max(0, int(round((end - start) * 1000))),
        })
    if not content:
        raise ValueError("No speech was transcribed (silent audio or wrong language?).")
    result = {"content": content, "lang": job["language"], "video": video,
              "transcriber": f"{backend}:{model or asr.default_model(backend, job['language'])}"}
    write_cache(cached, result)
    return result


def run_visual_job(job: dict, progress) -> dict:
    """Download the picture (if needed), then describe it ("visual") or only keep its frames
    ("frames"). Return the job result fields."""
    kind, source = resolve_source(job["source"])
    with tempfile.TemporaryDirectory(prefix="kiroku_") as tmp:
        if kind == "youtube":
            print(f"[{job['job_id'][:8]}] downloading video: {source}", flush=True)
            media, meta = download.fetch_video(source, Path(tmp), vision.HEIGHTS[job["detail"]])
            title = job["title"] or meta["title"]
        else:
            media = Path(source)
            title = job["title"] or media.stem
        total = util.probe_duration(media)
        if job["task"] == "frames":
            print(f"[{job['job_id'][:8]}] picking frames of {total}s", flush=True)
            batches = vision.prepare_frames(media, total, job["detail"], frames_dir(job["job_id"]))
            return {"batches": batches, "title": title, "duration_seconds": total,
                    "frame_count": sum(len(b["frames"]) for b in batches)}
        backend = job.get("vision") or "gateway"
        print(f"[{job['job_id'][:8]}] describing {total}s with {vision.model_name(backend)}", flush=True)
        scenes, links = vision.scene_log(media, total, title, job["detail"], progress, backend)
    return {"scenes": scenes, "links": links, "vision_model": vision.model_name(backend)}


def worker(store: JobStore, backend: str, model: str | None) -> None:
    while True:
        job_id = store.queue.get()
        job = store.get(job_id)
        if not job:
            continue
        store.update(job_id, status="active", started_at=time.time())
        t0 = time.time()
        try:
            if job["task"] in ("visual", "frames"):
                result = run_visual_job(
                    job, lambda i, n: store.update(job_id, progress=f"{i}/{n}"))
            else:
                result = run_job(job, backend, model)
            store.update(job_id, status="completed", finished_at=time.time(), **result)
            done = result.get("content") or result.get("scenes") or result.get("batches") or []
            print(f"[{job_id[:8]}] done: {len(done)} {'requests' if job['task'] == 'frames' else 'segments'} "
                  f"in {time.time() - t0:.0f}s", flush=True)
        except Exception as e:  # report every failure to n8n instead of crashing the worker
            shutil.rmtree(frames_dir(job_id), ignore_errors=True)
            traceback.print_exc()
            store.update(job_id, status="failed", finished_at=time.time(),
                         error=f"{type(e).__name__}: {e}")


class Server(ThreadingHTTPServer):
    # Workflow 2 fetches a request's 10 frames at once; the default backlog of 5 refuses some
    request_queue_size = 64


def make_handler(store: JobStore, backend: str, model: str | None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "kiroku-transcribe/1"

        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _job_frames(self) -> tuple[re.Match | None, dict | None]:
            """For /jobs/<id>/frames...: the path match and the job, or (None, None) after
            answering with an error."""
            m = re.fullmatch(r"/jobs/([0-9a-f]{32})/frames(?:/(\d{1,6})\.jpg)?", self.path)
            if not m:
                self._send(404, {"error": "Not found"})
                return None, None
            job = store.get(m[1])
            if not job or job.get("task") != "frames":
                self._send(404, {"error": "Unknown frames job (was the service restarted?)"})
                return None, None
            return m, job

        def do_GET(self) -> None:
            if self.path == "/health":
                return self._send(200, {
                    "status": "ok", "backend": backend,
                    "model": model or asr.DEFAULT_MODELS.get(backend),
                    "queued": store.queued(),
                })
            m = re.fullmatch(r"/jobs/([0-9a-f]{32})", self.path)
            if m:
                job = store.get(m[1])
                if not job:
                    return self._send(404, {"error": "Unknown job (was the service restarted?)"})
                return self._send(200, job)
            m, job = self._job_frames()
            if not m:
                return
            path = frames_dir(m[1]) / f"{m[2]}.jpg" if m[2] else None
            if not path or not path.is_file():
                return self._send(404, {"error": "No such frame (deleted already?)"})
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_DELETE(self) -> None:
            m, job = self._job_frames()
            if not m:
                return
            if m[2]:  # one frame cannot be deleted on its own
                return self._send(404, {"error": "Not found"})
            shutil.rmtree(frames_dir(m[1]), ignore_errors=True)
            self._send(200, {"deleted": True})

        def do_POST(self) -> None:
            if self.path != "/jobs":
                return self._send(404, {"error": "Not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                source = str(body.get("source") or "")
                language = str(body.get("language") or "vi")
                resolve_source(source)  # fail fast on a bad link, a missing file or language
                asr.parse_languages(language)
                task = str(body.get("task") or "transcribe")
                detail = str(body.get("detail") or "high")
                vision_backend = str(body.get("vision") or "gateway")
                if task not in TASKS:
                    raise ValueError(f"Unknown task: {task!r} (expected {', '.join(TASKS)})")
                if detail not in vision.HEIGHTS:
                    raise ValueError(f"Unknown detail: {detail!r} (expected high or low)")
                if vision_backend not in vision.BACKENDS:
                    raise ValueError(f"Unknown vision: {vision_backend!r} "
                                     f"(expected {' or '.join(vision.BACKENDS)})")
            except (ValueError, json.JSONDecodeError) as e:
                return self._send(400, {"error": str(e)})
            job = store.add(source, task=task, language=language, detail=detail,
                            vision=vision_backend, title=str(body.get("title") or ""))
            print(f"[{job['job_id'][:8]}] queued: {source}", flush=True)
            self._send(202, {"job_id": job["job_id"], "status": job["status"]})

        def log_message(self, fmt, *args) -> None:  # keep the console readable while n8n polls
            if not self.path.startswith("/jobs/"):
                sys.stderr.write(f"{self.address_string()} - {fmt % args}\n")

    return Handler


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="kiroku-ask local transcription service for n8n")
    p.add_argument("--host", default="127.0.0.1",
                   help="Address to listen on (default 127.0.0.1; on Linux use the Docker bridge IP, "
                        "e.g. 172.17.0.1, so containers can reach it)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--asr", default="auto", choices=["auto", "faster-whisper", "mlx-whisper"],
                   help="auto = mlx-whisper on Apple Silicon, faster-whisper elsewhere")
    p.add_argument("--whisper-model", help="Whisper model name (default: see asr.DEFAULT_MODELS)")
    args = p.parse_args(argv)

    backend = asr.default_backend() if args.asr == "auto" else args.asr
    # Jobs live in memory, so frames left by an earlier run can never be fetched again. Only
    # job folders are removed, in case KIROKU_FRAMES_DIR points at a folder holding other things.
    for leftover in FRAMES_DIR.glob("*"):
        if leftover.is_dir() and re.fullmatch(r"[0-9a-f]{32}", leftover.name):
            shutil.rmtree(leftover, ignore_errors=True)
    store = JobStore()
    threading.Thread(target=worker, args=(store, backend, args.whisper_model), daemon=True).start()

    server = Server((args.host, args.port), make_handler(store, backend, args.whisper_model))
    print(f"Transcription service on http://{args.host}:{args.port} "
          f"(backend {backend}, model {args.whisper_model or asr.DEFAULT_MODELS.get(backend)})")
    print("n8n (Docker) reaches it at http://host.docker.internal:%d. Ctrl+C to stop." % args.port,
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
