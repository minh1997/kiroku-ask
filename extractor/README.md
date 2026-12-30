# kiroku-ask extractor: process videos on your machine

The programs in this folder run on your own machine (Windows, Linux or an Apple Silicon Mac) and outside Docker, so they can use the GPU. An NVIDIA GPU is recommended on Windows and Linux; without one, Whisper runs on the CPU and is much slower. Intel Macs are not supported.

There are two programs, and you only need one of them to get a video into the database:

- `transcribe_server.py` is a local service that n8n calls. Workflows 1 and 2 need it.
- `ingest_video.py` is a command line for video files. It does not use n8n and starts no workflow.

## How the flows work

| | n8n workflows 1 and 2 | Command line |
|---|---|---|
| You start it from | The form of each workflow in n8n | A terminal: `python ingest_video.py ...` |
| Must be running | n8n, Postgres and `transcribe_server.py` | Postgres |
| Video source | YouTube link or video file | Video file |
| Transcript | Whisper on your machine | Whisper on your machine, or Gemini |
| Summary | The models you chose in workflow 1 | Gemini |
| Scene log | The model you chose in workflow 2 | Gemini, or a model in LM Studio |
| On-screen text (OCR) | No | Yes |
| API keys | n8n credentials | `GEMINI_API_KEY` in the terminal |
| Writes to Postgres | n8n | The script itself, through `PG_DSN` |
| Progress | **Executions** tab in n8n | The terminal |

Both write to the same tables, and workflow 3 answers questions from those tables. It does not matter which way a video came in.

### Workflow 1: transcript and summary

1. You submit a YouTube link or a file path in the form, with the spoken language.
2. n8n sends it to `transcribe_server.py`, which downloads the audio (YouTube only) and runs Whisper.
3. n8n checks the job every 15 seconds until the transcript is ready, for up to 6 hours.
4. n8n splits the transcript into 20-minute sections, summarizes each one, then writes an overall summary.
5. n8n saves everything to `livestreams`.

### Workflow 2: scene log

Run it after the video is in the database, with the same link or path. It stops with an error if it cannot find the video.

1. n8n looks the video up in `livestreams`.
2. `transcribe_server.py` picks the still frames that changed, at most one every 3 seconds. For a YouTube link it downloads the video first.
3. n8n fetches the frames and sends them to the vision model, 10 at a time. A failed group is tried up to 3 times.
4. n8n saves the result to `video_scenes` and `video_links`, then tells the service to delete the frames.

### Workflow 3: questions and answers

The chat only reads Postgres. It needs neither `transcribe_server.py` nor the original video.

### Command line: all steps in one run

`ingest_video.py` runs these steps in order. The transcript and summary are saved together, then the on-screen text, then the scene log:

| Step | How | Stored in |
|---|---|---|
| Transcript | Local Whisper, or Gemini | `livestreams.transcript` |
| Summary | Gemini, 20-minute sections then merged | `livestreams.summary`, `section_summaries` |
| On-screen text | ffmpeg + local OCR | `screen_text`, `video_links` |
| Scene log | Gemini watches the uploaded file in 10-minute chunks, or a model in LM Studio describes still frames (`--visual local`) | `video_scenes`, `video_links` |

With the default options the video file is uploaded to Gemini for the scene log. It never passes through the VPS: only text is written to Postgres.

### Add OCR to a video from workflow 1

If you ingested a video with workflow 1 and also want its on-screen text, run only the OCR step of the command line. This needs no Gemini key:

```bash
# The video was ingested from a file: use the same file name
python ingest_video.py ~/videos/live-10-11.mp4 --asr none --visual none --date 2026-11-10 --title "Live 10/11"

# The video was ingested from YouTube: use a downloaded copy and give the YouTube ID
python ingest_video.py ~/videos/copy.mp4 --asr none --visual none --video-id=YOUTUBE_ID --date 2026-11-10 --title "Live 10/11"
```

Every run of the command line also rewrites the date, title and language of the video, even when it skips steps. Pass `--date` and `--title` each time (and `--language` if it is not `vi`), or they go back to the file's date, the file name and `vi`.

## 1. Prepare the database

If Postgres was already running before, add the new tables (run once):

```bash
cd ..   # back to the kiroku-ask folder
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d livestream -f /docker-entrypoint-initdb.d/03-local-video.sql'
```

## 2. Install

Install Python 3.10+ and ffmpeg first; the commands for each system are under *Install the tools* in the [main README](../README.md#1-install-the-tools). Then run the commands for your system in the `extractor` folder.

They also install deno, which yt-dlp uses to run YouTube's JavaScript. If you already have Node.js 22 or newer you can leave `deno` out. The `nodejs` package of Ubuntu 24.04 is version 18, which is too old.

**Windows** (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-nvidia.txt deno
```

If PowerShell refuses to run `Activate.ps1`, run `Set-ExecutionPolicy -Scope Process RemoteSigned` in the same window and try again.

With an NVIDIA GPU, also install the two libraries Whisper needs (cuBLAS and cuDNN 9 for CUDA 12). The extractor finds them by itself:

```powershell
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

**Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-nvidia.txt deno
```

With an NVIDIA GPU, also install cuBLAS and cuDNN 9 for CUDA 12, and tell Linux where they are:

```bash
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
export LD_LIBRARY_PATH=$(python3 -c 'import os, nvidia.cublas, nvidia.cudnn; print(os.path.dirname(nvidia.cublas.__path__[0]) + "/cublas/lib:" + os.path.dirname(nvidia.cudnn.__path__[0]) + "/cudnn/lib")')
```

The `export` line only lasts for the current terminal. Run it again, with `.venv` active, before you start the extractor in a new one.

**Apple Silicon Mac**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-mac.txt deno
```

**Without an NVIDIA GPU** on Windows or Linux, use the same `requirements-nvidia.txt` and skip the NVIDIA libraries. A smaller model helps on a CPU, for example `--whisper-model small`, at the cost of accuracy.

On the first transcription the extractor prints `ASR: faster-whisper on GPU (float16)` when it uses the GPU, or `GPU not available (...)` when it falls back to the CPU.

**OCR on Windows and Linux** is only used by the command line (section 4), not by the n8n workflows. PaddleOCR needs `paddlepaddle` or `paddlepaddle-gpu` installed separately to match your CUDA version; see https://www.paddlepaddle.org.cn/install/quick. If it will not install, use EasyOCR: `pip install easyocr` and run with `--ocr easyocr`.

Libraries are imported lazily, so you only need the ones for the backends you use.

## 3. Connect to Postgres and set environment variables

Only the command line needs this section. For workflows 1 and 2, go to section 6.

If Postgres is on a VPS (the usual case), open an SSH tunnel in a separate terminal and leave it running while you ingest:

```bash
ssh -N -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes -L 5433:127.0.0.1:5432 user@VPS_IP
```

Then, in the terminal where you run the tool:

```bash
export GEMINI_API_KEY='...'
export PG_DSN='postgresql://livestream_app:PASSWORD@127.0.0.1:5433/livestream'
# gemini-3.8-flash is the default; change the model if needed:
# export GEMINI_MODEL='gemini-3.8-flash'
```

In PowerShell on Windows:

```powershell
$env:GEMINI_API_KEY = '...'
$env:PG_DSN = 'postgresql://livestream_app:PASSWORD@127.0.0.1:5433/livestream'
```

- `PASSWORD` is `LIVESTREAM_APP_PASSWORD` from the `.env` file on the VPS. If it contains special characters (`@`, `:`, `/`, `#`…) they must be URL-encoded; `@` becomes `%40`, for example.
- If Postgres runs on this same machine (local docker compose), use port `5432` instead of `5433`. You do not need a tunnel.
- For other options (Tailscale/WireGuard, an exposed port with an allowlist), see [Running on a VPS](../docs/vps.md#alternatives-to-the-ssh-tunnel).

The tool adds TCP keepalive settings to `PG_DSN` (`keepalives`, `keepalives_idle=30`, `keepalives_interval=10`, `keepalives_count=3`, `connect_timeout=15`) so a dead connection is detected in about a minute instead of hanging. Parameters you set yourself in `PG_DSN` are left untouched.

If the tunnel drops halfway, reopen it. When the connection is lost during a write, the tool retries 3 times (waiting 10 s, then 20 s). Each step (transcript, OCR, scene log) finishes completely before it opens a Postgres connection, then writes in a single transaction, commits and closes, so no connection is held while OCR or an upload runs for tens of minutes. Steps that were already written stay as they are; to run a missing step, use the `none` flags in section 4.

## 4. Run the command line

```bash
# Windows or Linux
python ingest_video.py ~/videos/live-10-11.mp4 --date 2026-11-10 --title "Live 10/11"

# Apple Silicon Mac (mlx-whisper is picked automatically)
python ingest_video.py ~/videos/live-10-11.mp4

# Whisper will not install: let Gemini transcribe
python ingest_video.py video.mp4 --asr gemini
```

Without `--date` the file's modification date is used. Without `--title` the file name is used.

Running the same file again updates the existing row instead of creating a duplicate. You can also re-run a single step; add the same `--date`, `--title` and `--language` as before, because every run rewrites them:

```bash
python ingest_video.py video.mp4 --asr none --ocr none --visual gemini   # redo only the scene log
python ingest_video.py video.mp4 --asr none --visual none                # redo only OCR
```

## 5. Command line options

| Option | Default | Notes |
|---|---|---|
| `--asr` | `auto` | `mlx-whisper` on Apple Silicon, `faster-whisper` elsewhere. `gemini` if Whisper will not install, `none` to skip |
| `--whisper-model` | `kiendt/PhoWhisper-large-ct2` (faster-whisper), `mlx-community/whisper-large-v3-mlx` (mlx-whisper) | PhoWhisper is VinAI's Whisper fine-tuned for Vietnamese; for any other language faster-whisper defaults to `large-v3`. `mlx-community/whisper-large-v3-turbo` is several times faster on a Mac. |
| `--ocr` | `auto` | Tries PaddleOCR first, falls back to EasyOCR |
| `--language` | `vi` | Language of the video, for ASR and OCR: `vi`, `en`, `ja`, or `ja+en` when the speakers switch between both (see section 7) |
| `--resolution` | `high` | `high` lets Gemini read links and small text; `low` is about 3x cheaper |
| `--fps` | `1` | Frames per second fed to OCR |
| `--hash-threshold` | `6` | Lower = keep more frames = slower OCR but fewer misses |
| `--scene-chunk-seconds` | `600` | Length of each chunk sent to Gemini. Lower to `300` on MAX_TOKENS errors. |
| `--no-summary` | | Skip the summary step |

CTranslate2 (the engine behind faster-whisper) has no Metal backend, so on a Mac faster-whisper only runs on the CPU. Apple Silicon uses `mlx-whisper` for that reason.

## 6. Local service for n8n (workflows 1 and 2)

`transcribe_server.py` lets n8n use the Whisper on this machine. n8n runs in Docker, where a Mac's GPU is not available, so the service runs natively and n8n calls it over HTTP.

Activate `.venv` as in section 2, then:

```bash
python transcribe_server.py                    # Windows and Mac: listens on 127.0.0.1:8765
python transcribe_server.py --host 172.17.0.1  # Linux: listens on the Docker bridge address
python transcribe_server.py --whisper-model mlx-community/whisper-large-v3-turbo   # faster on a Mac
```

The same service also picks the frames for workflow 2 (see below).

Keep it running while you use workflow 1 or 2. It needs no database access and no API key. You give it a YouTube link (it downloads only the audio, with yt-dlp) or a file path on this machine; it runs Whisper and returns the segments, and n8n does the summary and writes to Postgres. Jobs run one at a time and are kept in memory only, so restarting the service forgets unfinished ones.

- The first job downloads the Whisper model (about 3 GB for large-v3).
- n8n in Docker Desktop (Mac/Windows) reaches the service at `http://host.docker.internal:8765`. On Linux, `docker-compose.yml` maps that name to the Docker bridge address, which is why the service has to listen on `172.17.0.1` there. Never use `0.0.0.0` on a machine exposed to the Internet. If ufw is on, let the containers in with `sudo ufw allow from 172.16.0.0/12 to any port 8765 proto tcp`.
- Finished transcripts are kept in `~/.cache/kiroku-ask/transcripts` (change it with `KIROKU_CACHE_DIR`). Running workflow 1 again with the same video, language and Whisper model reuses them instead of transcribing again. Delete the folder to transcribe afresh; a file that changed is transcribed again by itself.
- If YouTube downloads fail with `HTTP Error 403: Forbidden` or stop early, update yt-dlp with `pip install -U "yt-dlp[default]"` and start the service again. YouTube changes often, so this is needed every few months.
- To check that it is running: `curl http://localhost:8765/health`, or `curl http://172.17.0.1:8765/health` on Linux.

| Option | Default | Notes |
|---|---|---|
| `--asr` | `auto` | `mlx-whisper` on Apple Silicon, `faster-whisper` elsewhere |
| `--whisper-model` | see `--whisper-model` above | |
| `--host`, `--port` | `127.0.0.1`, `8765` | If you change the port, also change `LOCAL_ASR_URL` in the *Prepare input* node of workflow 1 and `LOCAL_URL` in that of workflow 2 |

### Scene log with a model in LM Studio from the command line

`--visual local` extracts frames, keeps those that changed and sends them in groups of 10 to a vision model running in LM Studio on this machine (`vision.py`). Load a model that accepts images and start LM Studio's local server; the defaults match Gemma 4 12B on port 1234:

| Variable | Default | Notes |
|---|---|---|
| `LOCAL_VISION_BASE_URL` | `http://127.0.0.1:1234/v1` | LM Studio's OpenAI-compatible server |
| `LOCAL_VISION_MODEL` | `google/gemma-4-12b` | The id shown by `curl localhost:1234/v1/models`; must accept images |
| `LOCAL_VISION_API_KEY` | | Only if you turned on authentication in LM Studio |

One group of 10 frames takes 20 seconds to 3 minutes (Gemma 4 12B, 8-bit, MLX, Apple Silicon, about 16 tokens per second). A reply is capped at 6,000 tokens, because a small model sometimes repeats itself without end; a cut-off reply is asked for again (5 attempts). LM Studio answers with the model that is loaded even when the name differs, so check that it is a vision model. To run it: `python ingest_video.py video.mp4 --asr none --ocr none --visual local`.

### Frames for an n8n AI agent (workflow 2)

For workflow 2 the service picks the frames exactly as `vision.py` does and keeps them as JPEG files in `~/.cache/kiroku-ask/frames/<job>` (change it with `KIROKU_FRAMES_DIR`); n8n downloads them from `/jobs/<job>/frames/<second>.jpg` and sends them to its own AI agent, so no vision variable is needed here. The workflow deletes them when it finishes or gives up. Frames left behind, for example when n8n stops halfway, are deleted when the job is forgotten (after 50 newer jobs) and every time the service starts. Expect roughly 50 to 150 KB per frame at **High** detail (an estimate; a 240p test video took 19 KB), so tens of MB for a 2-hour stream.

Jobs share one queue, so a transcription waits while a scene log is being made. Picking frames takes only a few minutes, because the model is called by n8n afterwards.

## 7. Languages and mixed-language videos

Whisper transcribes in one language per call and can silently drop, translate or invent text for speech in any other language. Always set the language that is spoken in the video. With the wrong one the job still finishes, but the transcript is wrong.

For videos in which the speakers switch between languages, join the codes with `+`: `ja+en`. The audio is cut at short pauses, Whisper guesses the language of each piece (choosing only among the given languages), and each stretch is transcribed in its own language (`mixed_language.py`).

- It works for switches between sentences. An English word inside a Japanese sentence stays in the Japanese stretch and may be written in katakana.
- Very short interjections (under half a second) next to a switch can be lost.
- It is slower, because the language of every piece has to be detected. Use a single language when the video has only one.
- It needs a multilingual model, so do not combine it with PhoWhisper.
- On-screen text: EasyOCR reads all the given languages; PaddleOCR loads one model (`ja` also reads English).

## 8. How the OCR step works

A 2-hour video at 1 frame per second gives 7,200 images, but most of them are near-identical. The tool:

1. Extracts frames with ffmpeg.
2. Computes a dHash for each frame and drops frames that look almost the same as the previous kept one (while still keeping at least one frame every 30 seconds).
3. OCRs the remaining frames.
4. Merges consecutive frames with the same text into one row with a `start_sec` and an `end_sec`.
5. Extracts URLs with a regex over a list of domain suffixes, skipping strings made only of digits and dots (so a price like `990.000` is not mistaken for a link).

Step 2 only saves time; step 4 decides the final result, so a low `--hash-threshold` still gives correct output, just more slowly.

## 9. Notes

- Given a YouTube link, Gemini can only process public videos. An uploaded file has no such restriction, so private videos work when you ingest the file.
- Files uploaded to Gemini are kept for 48 hours and then deleted automatically; the tool also deletes them as soon as it is done.
- Very long videos are best split first, since the upload can take a long time.
- Gemini charges for the amount of video watched, paid once at ingest time. Q&A afterwards only reads Postgres.
