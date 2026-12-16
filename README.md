# kiroku-ask

**Ask your video recordings anything.** *Kiroku* (記録) is Japanese for "record": kiroku-ask turns livestreams and video files into a timestamped record — what was said, what was shown on screen, which links were opened — and lets you chat with it.

- **Ask by date or by title:** "What was yesterday's stream about?", "In the lipstick video, when does the red shirt appear?", "What discount code was on the slide?"
- **Answers point to the moment:** every answer carries a `[hh:mm:ss]` timestamp, and YouTube videos get a link that jumps to that second.
- **Four layers per video:** transcript, summary, on-screen text (OCR) and a visual scene log, plus every link seen or spoken.
- **YouTube or local files:** public YouTube videos are ingested inside n8n; private recordings are processed on your own GPU machine, and only text is sent to the server.
- **Plain SQL, no vector database:** everything is stored in Postgres with timestamps; the AI agent reads it through read-only tools.

Built with n8n, Postgres, Gemini, Whisper and OCR, running in Docker.

```
kiroku-ask/
├── docker-compose.yml          # n8n + shared Postgres 16 (+ optional Caddy HTTPS for a VPS)
├── Caddyfile                   # HTTPS reverse proxy when running on a VPS
├── .env.example                # passwords and keys — copy to .env
├── init-db/
│   ├── 01-livestream.sh        # "livestream" database, 2 users, livestreams table
│   ├── 02-visual-log.sql       # video_scenes (scene log) + video_links
│   └── 03-local-video.sql      # screen_text (OCR) + columns for videos ingested from files
├── workflows/
│   ├── 1-ingest-and-summarize.json   # YouTube: link → transcript + summary
│   ├── 2-qa-chat.json                # Q&A chat (9 Postgres tools + segment re-watch)
│   ├── 3-visual-analysis.json        # YouTube: Gemini watches the video → scene log + links
│   ├── 4-ingest-local-transcription.json  # YouTube link or file path → local Whisper → summary
│   ├── 5-visual-analysis-gateway.json     # video → frames → vision model behind a gateway → scene log + links
│   ├── 6-visual-analysis-local.json       # the same with a vision model in LM Studio on this machine
│   └── 7-visual-analysis-agent.json       # the same, described by an n8n AI agent with any chat model
└── extractor/                  # RUNS ON YOUR MACHINE: ingest video files (NVIDIA GPU / Apple Silicon)
    ├── ingest_video.py         # one command: transcript + summary + OCR + scene log
    ├── transcribe_server.py    # local service that workflows 4, 5, 6 and 7 call
    └── README.md               # per-platform setup
```

**Two ways to ingest, one shared database and one shared agent:**

| | Public YouTube video | Local video file |
|---|---|---|
| Tool | Workflows 1 + 3 in n8n | `extractor/ingest_video.py` |
| Transcript | YouTube captions via Supadata | Local Whisper, or Gemini |
| On-screen text | Read by Gemini (may get a few characters wrong) | **Local OCR** (character-exact) |
| Scene log | Gemini reads the YouTube link | Gemini reads the uploaded file |
| Works with private videos | No | Yes |
| Must wait for YouTube processing | Yes (~30–60 minutes after the stream ends) | No |

**Workflow 4** sits in between: an n8n form like workflow 1, but the transcript is made by Whisper **on your own machine** (`extractor/transcribe_server.py`, Metal on Apple Silicon, CUDA on NVIDIA). It accepts a YouTube link (only the audio is downloaded, with yt-dlp) or the path of a video file on that machine. Nothing is sent to a cloud transcription service: if the local service is not running or fails, the workflow stops and says why.

One Postgres container holds 2 databases:

| Database | Used for | User |
|---|---|---|
| `n8n` | n8n's own workflows, credentials and execution history | `POSTGRES_USER` in .env |
| `livestream` | `livestreams` (summary + transcript), `video_scenes` (scene log), `screen_text` (OCR text), `video_links` (links) | `livestream_app` (write), `livestream_reader` (read-only) |

The Q&A agent only uses the **read-only** user, so even if the model calls a tool wrongly it cannot modify or delete data.

**Split deployment (recommended):**

```
┌──────────── VPS (always on, no GPU) ───────────────┐        ┌─ Personal machine (GPU) ──┐
│  Caddy :443 ──► n8n 127.0.0.1:5678                  │        │  extractor/ingest_video.py│
│                  │                                  │  SSH   │  Whisper · OCR · ffmpeg   │
│                  ▼                                  │ tunnel │  uploads straight to      │
│             Postgres 127.0.0.1:5432  ◄──────────────┼────────┤  Gemini · 127.0.0.1:5433  │
└─────────────────────────────────────────────────────┘  text  └───────────────────────────┘
```

Video files **never pass through the VPS**: the personal machine processes them, uploads the video straight to Gemini (if used), and writes only text (transcript, summary, OCR text, scene log, links) to Postgres on the VPS. See [Running on a VPS](#running-on-a-vps).

The videos and users are Vietnamese, so summaries, scene descriptions and agent answers are produced in Vietnamese; prompts and code are in English.

---

## 1. Start

```bash
git clone https://github.com/minh1997/kiroku-ask.git
cd kiroku-ask
cp .env.example .env
openssl rand -hex 32      # paste the output into N8N_ENCRYPTION_KEY
# change the passwords in .env
docker compose up -d
docker compose logs postgres | grep "Created database livestream"
```

Open http://localhost:5678 and create the owner account. (On a VPS, read [Running on a VPS](#running-on-a-vps) first.)

> The scripts in `init-db/` **only run the first time** (while the Postgres volume is empty). If you already have an older volume, run them by hand:
> ```bash
> docker compose exec postgres bash /docker-entrypoint-initdb.d/01-livestream.sh   # only if the livestream database does not exist yet
> docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d livestream -f /docker-entrypoint-initdb.d/02-visual-log.sql'
> docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d livestream -f /docker-entrypoint-initdb.d/03-local-video.sql'
> ```
> Scripts 02 and 03 are safe to run any number of times.

## Running on a VPS

### a) n8n behind HTTPS

Postgres and n8n both bind to `127.0.0.1` in `docker-compose.yml`, so **none of their ports are exposed to the Internet**. Reach n8n through Caddy (a reverse proxy that obtains a Let's Encrypt certificate automatically):

1. Point the DNS (A record) of a domain such as `n8n.your-domain.com` at the VPS IP.
2. Open only ports 22, 80 and 443 in the VPS firewall. With ufw: `ufw allow OpenSSH && ufw allow 80,443/tcp && ufw enable`.
3. In `.env`, use the VPS block:
   ```
   N8N_HOST=n8n.your-domain.com
   N8N_PROTOCOL=https
   WEBHOOK_URL=https://n8n.your-domain.com/
   N8N_SECURE_COOKIE=true
   N8N_PROXY_HOPS=1
   ```
4. Start with Caddy: `docker compose --profile https up -d`

> Docker writes iptables rules directly and **bypasses ufw**: a port published as `"5678:5678"` is reachable from the Internet even if ufw blocks it. So do not edit the `127.0.0.1:...` lines in `docker-compose.yml`.

If nginx/Caddy is already installed on the VPS, drop `--profile https` and point that proxy at `127.0.0.1:5678` (enable WebSocket — the n8n editor needs it).

### b) Connect the personal machine to Postgres with an SSH tunnel

On the personal machine, open a separate terminal and leave it running while you ingest:

```bash
ssh -N -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes \
    -L 5433:127.0.0.1:5432 user@VPS_IP
```

Local port `5433` avoids clashing with a Postgres that may already run on the personal machine. Then:

```bash
export PG_DSN='postgresql://livestream_app:PASSWORD@127.0.0.1:5433/livestream'
```

Windows: OpenSSH ships with Windows 10/11; run the same command in PowerShell (`$env:PG_DSN = '...'`).

A tunnel drop does not lose work: `ingest_video.py` only opens a Postgres connection **after** each step has finished, writes + commits and closes right away, and retries 3 times if the connection is lost. Just reopen the tunnel while it waits. For a tunnel that reconnects by itself, use `autossh -M 0 -N -o ServerAliveInterval=30 -L 5433:127.0.0.1:5432 user@VPS_IP`.

### c) Alternatives to the SSH tunnel

| Option | When | Notes |
|---|---|---|
| **SSH tunnel** (default) | You can already SSH into the VPS | Nothing to install; open the tunnel each time you ingest. |
| **Tailscale / WireGuard** | Your home IP changes, or you want an always-on link | Install on both the VPS and the personal machine. Bind Postgres to the VPS's Tailscale IP, e.g. `"100.x.y.z:5432:5432"` (never `0.0.0.0`), then `PG_DSN=...@100.x.y.z:5432/...`. Tailscale must be up before Docker, otherwise Postgres cannot bind that IP. |
| **Expose port 5432 to the Internet** | Not recommended | Mandatory: firewall allowlist with only your IP, TLS on Postgres and `sslmode=verify-full` in `PG_DSN`, strong passwords. Bots scan port 5432 constantly. |

## 2. API keys

| Service | Where to get it | Notes |
|---|---|---|
| Supadata | supadata.ai → Dashboard → API key | Only for workflow 1; not needed if you ingest with workflow 4. The free plan has 100 credits/month. Videos without captions are transcribed by AI (costs more credits). |
| YouTube Data API v3 | Google Cloud Console → enable *YouTube Data API v3* → Credentials → API key | Only for workflow 1. Free; used for the title and the **actual stream start time**. Optional if you always enter the date in the form. |
| OpenAI | platform.openai.com | Can be swapped for Gemini/Claude (see section 6). |
| Gemini | aistudio.google.com → Get API key | Used by workflow 3, the `rewatch_segment` tool and the extractor. With YouTube links it can only see **public** videos. |

## 3. Create credentials in n8n (Overview → Credentials → Create)

| Suggested name | Credential type | Settings |
|---|---|---|
| YouTube API key | **Query Auth** | Name: `key` · Value: YouTube API key |
| Supadata | **Header Auth** | Name: `x-api-key` · Value: Supadata API key |
| Gemini | **Header Auth** | Name: `x-goog-api-key` · Value: Gemini API key |
| OpenAI | **OpenAI** | API key |
| Postgres livestream (write) | **Postgres** | Host `postgres` · Database `livestream` · User `livestream_app` · Password `LIVESTREAM_APP_PASSWORD` · Port 5432 · SSL disable |
| Postgres livestream (read) | **Postgres** | Same, but User `livestream_reader` · Password `LIVESTREAM_READER_PASSWORD` |

The host is `postgres` (the service name in docker-compose), **not** `localhost`.

## 4. Import the workflows

Workflows → **Import from File** → pick each file in `workflows/`, then assign credentials to the nodes:

**Workflow 1 – Ingest and summarize**

- `YouTube: video details` → YouTube API key
- `Supadata: get transcript` and `Supadata: check job` → Supadata
- `Section summary model`, `Overall summary model` → OpenAI
- `Save to Postgres` → Postgres livestream (**write**)

**Workflow 2 – Q&A chat**

- `Assistant model` → OpenAI
- 9 Postgres tools → Postgres livestream (**read**): `find_by_date`, `find_by_title`, `read_transcript`, `list_recent`, `search_scenes`, `read_scene_log`, `read_moment`, `search_screen_text`, `list_links`
- `rewatch_segment` → Gemini (public YouTube videos only)

**Workflow 3 – Visual analysis**

- `Look up livestream`, `Save scenes & links` → Postgres livestream (**write**)
- `Gemini: analyze chunk` → Gemini

**Workflow 4 – Ingest with local transcription**

- `Section summary model`, `Overall summary model` → OpenAI
- `Save to Postgres` → Postgres livestream (**write**)
- The local nodes need no credential. They call `http://host.docker.internal:8765` (set in the *Prepare input* node).

**Workflow 5 – Visual analysis with gateway**

- `Look up video`, `Save scenes & links` → Postgres livestream (**write**)
- The gateway is configured on the machine running the service, not in n8n: see `extractor/README.md`.

**Workflow 6 – Visual analysis with local model (LM Studio)**

- `Look up video`, `Save scenes & links` → Postgres livestream (**write**)
- No AI credential: the model runs in LM Studio on the machine running the service (see `extractor/README.md`).

**Workflow 7 – Visual analysis with an n8n AI agent**

- `Look up video`, `Save scenes & links` → Postgres livestream (**write**)
- `Vision model` → the credential of the chat model you attach (OpenAI by default, `gpt-5-mini`)

Set the workflows you use to **Active**. Workflow 4 needs n8n and the transcription service on the same machine; on a VPS it only works if you forward the service's port to the VPS.

## 5. Usage

**Ingest a livestream:** open the *Livestream form* node → copy the form's **Production URL** → paste a YouTube link.

- Leave *Stream date* empty → it is taken from the actual start time on YouTube, converted to Vietnam time.
- Enter a date → overrides the automatic date (useful when a stream runs past midnight).
- Processing takes a few minutes. Follow progress in the **Executions** tab.
- Ingesting the same video again **updates** the existing row instead of creating a duplicate.

**Ingest with local transcription (workflow 4):** first start the service on your machine and leave it running:

```bash
cd extractor && source .venv/bin/activate
python transcribe_server.py      # http://127.0.0.1:8765, mlx-whisper on a Mac
```

Then open the workflow 4 form, choose the language actually spoken (`vi`, `en`, `ja`, or `ja+en` for videos that switch between Japanese and English) and paste a YouTube link, or a file path on that machine such as `~/Movies/live.mp4`. n8n checks on the job every 15 seconds (for up to 6 hours). How long transcription takes depends on the chip and the Whisper model; `whisper-large-v3-turbo` is several times faster than `large-v3`. The summary and the save to Postgres are the same as workflow 1. Run `ingest_video.py` afterwards if you also want OCR or the scene log for a file.

**Visual analysis** (after ingesting with workflow 1 or 4): open the workflow 3 form → paste the same link.

- Gemini watches the video in 10-minute chunks, 1 frame per second, with audio.
- It writes a **scene log** (each time the picture changes: slide change, a web page opened, a change of clothes, a product held up…) with colours and on-screen text, plus a **list of links** seen on screen or read out loud.
- A 2-hour stream takes about 10–30 minutes. Re-running replaces the previous Gemini data; links found by OCR are kept.

**Visual analysis without Gemini (workflow 5):** the same scene log, made by a vision model behind an OpenAI-compatible gateway (default `codex/gpt-5.6-sol` at `http://127.0.0.1:20128/v1`). Start `transcribe_server.py`, ingest the video first, then paste the same link or file path into the workflow 5 form.

- Works with local files and YouTube links. Only still frames are sent to the gateway (which may forward them to a cloud provider); the model sees no motion and hears no sound.
- At most one frame every 3 seconds, so timestamps can be off by about 3 seconds and shorter shots can be missed. Very small text can be misread.
- Measured on a fast-cut 720p video: about 25,000 tokens and 1 minute per minute of video at **High** detail. Videos that change less need fewer frames.
- Workflows 3 and 5 write to the same place: the last one run for a video wins.

**Visual analysis with a local model (workflow 6):** the same as workflow 5, but the frames go to a vision model running in LM Studio on the same machine as `transcribe_server.py` (default `google/gemma-4-12b` at `http://127.0.0.1:1234/v1`). No frame leaves the machine and no tokens are paid for.

- In LM Studio: download and load a model that accepts images (Gemma 4 12B needs about 13 GB of memory at 8-bit), then start the local server (*Developer* → *Start server*, port 1234).
- Much slower than a cloud model. Gemma 4 12B (8-bit, MLX) writes about 16 tokens per second, so one group of 10 frames takes 20 seconds to 3 minutes; screen recordings full of code are the slow end. An 85-minute stream (78 groups) takes roughly 1.5–4 hours. n8n waits up to 8 hours. Follow each request in the service's terminal.
- A 12B model notices much less than workflow 5: in a test on a coding stream it described the same screen again and again, while `codex/gpt-5.6-sol` noted each pop-up, scroll and line being typed. Use it when the frames must stay on this machine or the gateway is not available. Workflows 3, 5 and 6 write to the same place: the last one run for a video wins.

**Visual analysis with an n8n AI agent (workflow 7):** the service only picks the frames (the same ones as workflows 5 and 6) and keeps them; n8n sends them, 10 at a time, to the **Describe frames** agent, so the model and the wording are chosen in n8n.

- Swap **Vision model** for any chat model node that accepts images: OpenAI, Google Gemini, Anthropic, Ollama, OpenRouter… For LM Studio or another OpenAI-compatible server, use an OpenAI credential with that server's Base URL (from Docker: `http://host.docker.internal:1234/v1`). The model's timeout is set to 10 minutes for slow local models.
- Edit the prompt and the system message in the agent. Keep the JSON keys of the system message: the **Check reply** node reads them, tidies the scenes as workflow 5 does, and asks again (3 attempts, 20 seconds apart) when the reply is not valid JSON or the model fails.
- Each group of 10 frames is one step you can open under Executions. The frames are deleted from the service when the workflow finishes or gives up; n8n keeps its copy with the execution (roughly 0.5–1.5 MB per group at **High** detail, an estimate) until executions are pruned after 14 days.
- Workflows 3, 5, 6 and 7 write to the same place: the last one run for a video wins.

**Ingest a local video file** (PC with an NVIDIA GPU or Apple Silicon Mac): see `extractor/README.md`. One command does all 4 steps:

```bash
cd extractor
python ingest_video.py ~/videos/live-10-11.mp4 --date 2026-11-10 --title "Live 10/11"
```

**Q&A:** open workflow 2 → **Open chat**. Examples (ask in Vietnamese or English):

- "What was yesterday's video about?" → lookup by date
- "Did the lipstick stream mention the price?" → lookup by **title**, then read the transcript
- "When does the red shirt appear?" / "What product is she holding?" / "How many people are there?" → search the scene log
- "What price is on the slide?" / "What is the discount code?" → search the OCR text (character-exact)
- "What does he say about Final Cut, and what is on screen at that moment?" → speech and picture of the same time range, side by side (`read_moment`)
- "Which links were opened in this video?" → list links, times and source (screen or speech)
- "Which videos are there recently?"

Answers always include timestamps. YouTube videos also get a link that jumps to the exact second; local files only get the timestamp and file name.

To embed the chat elsewhere: enable *Make Chat Publicly Available* on the chat node. For Telegram: replace the chat node with a **Telegram Trigger**, add a **Telegram → Send Message** node that sends `{{ $json.output }}`, and set the `sessionKey` of *Conversation memory* to the chat id.

## 6. Customization

- **Change model:** delete a *… model* node (OpenAI) and connect a Google Gemini / Anthropic Chat Model node in its place. A small model (gpt-5-mini, Gemini Flash…) is enough for section summaries; the overall summary and the assistant may use a stronger one.
- **Section length:** change `CHUNK_MS` in the *Split into 20-minute sections* node (default 20 minutes).
- **Prompts:** edit them directly in *Summarize each section*, *Overall summary*, and the System Message of *Livestream assistant*.
- **Auto-ingest new livestreams:** add a workflow with a *Schedule Trigger* + YouTube Data API (`search?channelId=…&eventType=completed&type=video`) to find new streams and call workflow 1 (change its form trigger to an *Execute Workflow Trigger*, or call it through a Webhook).

## 7. Cost & accuracy of the visual analysis

- Per the Gemini docs, video costs about **300 tokens/second at high resolution** and about **100 tokens/second at low resolution**. A 2-hour stream ≈ 2.2 million input tokens (high) or ≈ 0.7 million (low), **paid once at analysis time**; Q&A afterwards only reads Postgres, so it is very cheap. Check the current price of the model on the Gemini API page.
- To read **links in the address bar** or small text on slides, choose **High** resolution. Low resolution is enough for questions about clothing, colours and objects.
- The Gemini free tier is limited to 8 hours of YouTube video per day.
- At 1 frame per second, very quick actions between two seconds can be missed. AI-written timestamps may be a few seconds off; the YouTube link in the answer lets you check quickly.
- The agent has a `rewatch_segment` tool that lets Gemini re-watch a segment of ≤ 3 minutes when the log lacks detail, costing only that segment.
- The default model is `gemini-3.8-flash` (change it in the URL of the `Gemini: analyze chunk` and `rewatch_segment` nodes). Change the chunk length with `CHUNK_SECONDS` in the `Split into 10-minute chunks` node.

**When do you need a vector database (pgvector)?** Only when the question **does not say which video** — e.g. "which video ever talked about product X?" — or to search by an example image. Asking by date or by title is faster and more accurate with SQL as it is now, because the agent reads all the data of that video rather than a few retrieved fragments.

If you need it later, switch the Docker image to `pgvector/pgvector`, add a vector column to the existing tables and add one search tool — nothing has to be rebuilt.

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Could not determine the stream date` | YouTube API key not assigned → enter the date in the form, or check the credential. |
| `Could not get a transcript` | The video is private / still live, or Supadata credits ran out. |
| `Supadata was still processing after 15 minutes` | The AI transcription job took too long → try again later. |
| Postgres says `password authentication failed` | Changing passwords in .env **after** the first start has no effect — change them with `ALTER USER … PASSWORD …` or delete the volume (loses data). |
| `Video ... is not in the livestreams table yet` (workflow 3) | Ingest the video with workflow 1 first. |
| Gemini error / `returned nothing` | The video is private or unlisted, wrong API key, or the free tier's 8 hours/day limit was reached. |
| `invalid JSON (finishReason=MAX_TOKENS)` | Too many scenes in a chunk → lower `CHUNK_SECONDS` to 300. |
| The agent says the stream has no visual analysis | Run workflow 3 (YouTube video), workflow 5 or `ingest_video.py` (file) for that video. |
| `extractor` cannot connect to Postgres | Is the SSH tunnel still running? Does `PG_DSN` use the tunnel's local port (`5433`)? Try `psql "$PG_DSN" -c 'select 1'`. |
| Workflow 3 says `column "produced_by" does not exist` | The database is missing migration 03 — run the commands in section 1. |
| n8n is not reachable on the domain | Does DNS point at the VPS, are ports 80/443 open, did you start with `--profile https`? See `docker compose logs caddy`. |
| Workflow 4: `the service is not reachable at http://host.docker.internal:8765` | `transcribe_server.py` is not running, or listens on another port. Check `curl localhost:8765/health`. On Linux, start it with `--host 172.17.0.1`. |
| Workflow 5: `the service returned no scenes` | The service is running older code: stop it (Ctrl+C) and start it again. |
| Workflow 5: `Vision model ... failed` | The gateway is not running, requires a key (`VISION_API_KEY`) or does not know the model (`VISION_MODEL`). Set them in the terminal before starting `transcribe_server.py`. |
| Workflow 5: `Video not found in the database` | Ingest the video first, and enter the same link or file path. |
| Workflow 6: `... (is LM Studio open, with its local server started?)` | Open LM Studio and start its local server on port 1234 (or set `LOCAL_VISION_BASE_URL`). |
| Workflow 6: `Vision model ... failed: HTTP 400` | The model loaded in LM Studio does not accept images. LM Studio answers with whichever model is loaded, even if its name differs from `LOCAL_VISION_MODEL`, so load a vision model (check with `curl localhost:1234/v1/models`). |
| Workflow 6: `the reply was cut off` | The model kept repeating itself in all 5 attempts. Run the workflow again, or try **Low** detail. |
| Workflow 7: `Picking frames failed: ... running older code` | Stop `transcribe_server.py` (Ctrl+C) and start it again. |
| Workflow 7: `Describing request n/m ... failed 3 times: the model failed: ...` | The chat model's credential, model name or server is wrong, or it hit a rate limit. Fix it and run the workflow again; nothing was saved. |
| Workflow 7: `... failed 3 times: no scene JSON in the reply` | The model does not follow the JSON format: try a stronger model, or check that the system message still describes the JSON keys. |
| Workflow 4: `File not found on the machine running the transcription service` | The path is resolved on the machine running the service, not inside Docker. Use an absolute path (`~/...` works). |
| Workflow 4: `Unsupported language: ja+en` | The transcription service is running older code. Stop it (Ctrl+C) and start it again. |
| Parts of the transcript are missing or make no sense | The wrong language was chosen, or the video mixes languages → ingest it again with the right one (`ja+en` for Japanese and English). |
| Workflow 4: `Rate limit reached` / `at capacity` while summarizing | Sections are summarized one at a time; failed ones are tried again every minute, up to 20 rounds. If it still fails, run the workflow again later with the same link and language: the transcript is kept on disk, only the summary is redone. |
| Workflow 4: `Could not summarize section ...` | A permanent error (wrong key, unknown model). Fix the model node, then run the workflow again; the transcript is kept. |
| Workflow 4: `still active after 6 hours` (or `still queued`) | Very long video, a slow CPU-only backend, or other jobs ahead in the queue. Raise the `1440` limit in *Local job finished?* or use a smaller Whisper model. |
| Workflow 4: `the service was restarted while the job was running` | Jobs live in the service's memory. Run the workflow again. |
| The agent does not use `search_screen_text` | That video has no OCR data (`ocr_at` is empty) — run `ingest_video.py`. |
| A tool returns nothing although data exists | Check the `stream_date` column (Vietnam time) — a 6 a.m. stream in Vietnam is the previous day in UTC; the workflow converts this automatically. |

**Back up the livestream data:**

```bash
docker compose exec postgres pg_dump -U livestream_app livestream > livestream_backup.sql
```

Keep `N8N_ENCRYPTION_KEY`: without it n8n cannot decrypt the stored credentials.
