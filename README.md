# kiroku-ask

**Ask your video recordings anything.** *Kiroku* (記録) is Japanese for "record": kiroku-ask turns livestreams and video files into a timestamped record — what was said, what was shown on screen, which links were opened — and lets you chat with it.

- **Ask by date or by title:** "What was yesterday's stream about?", "In the lipstick video, when does the red shirt appear?", "What discount code was on the slide?"
- **Answers point to the moment:** every answer carries a `[hh:mm:ss]` timestamp, and YouTube videos get a link that jumps to that second.
- **Layers per video:** transcript, summary and a visual scene log, plus every link seen on screen (on-screen text by OCR as well, with the optional command line).
- **YouTube or local files:** a YouTube link or a video file is transcribed by Whisper on your own machine (Metal or CUDA); only text is sent to the server.
- **Bring your own key (BYOK):** the n8n workflows call the AI models with your own API keys. Pick a provider for each step, or run a local model and use no key at all.
- **Plain SQL, no vector database:** everything is stored in Postgres with timestamps; the AI agent reads it through read-only tools.

Built with n8n, Postgres, Whisper and any chat model that reads images, running in Docker.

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
│   ├── 1-ingest-local-transcription.json  # YouTube link or file path → local Whisper → summary
│   ├── 2-visual-analysis-agent.json       # video → frames → n8n AI agent with any chat model → scene log + links
│   └── 3-qa-chat.json                     # Q&A chat (9 Postgres tools)
└── extractor/                  # RUNS ON YOUR MACHINE (NVIDIA GPU / Apple Silicon)
    ├── transcribe_server.py    # local service that workflows 1 and 2 call
    ├── ingest_video.py         # optional command line: transcript + summary + OCR + scene log of a file
    └── README.md               # per-platform setup
```

**Three workflows, one shared database:**

| Workflow | What it does |
|---|---|
| **1 – Ingest with local transcription** | n8n form: a YouTube link (only the audio is downloaded, with yt-dlp) or the path of a video file → Whisper **on your own machine** (`extractor/transcribe_server.py`, Metal on Apple Silicon, CUDA on NVIDIA) → summary → `livestreams`. Nothing is sent to a cloud transcription service: if the local service is not running or fails, the workflow stops and says why. |
| **2 – Visual analysis with an n8n AI agent** | The same link or path → the service picks still frames → an n8n AI agent describes them with any chat model that accepts images → scene log + links. |
| **3 – Q&A chat** | Answers questions by date or title from the data above, through read-only tools. |

`extractor/ingest_video.py` is an optional command line for files, which also reads on-screen text (OCR); see `extractor/README.md`.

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
│                  ▼                                  │ tunnel │                           │
│             Postgres 127.0.0.1:5432  ◄──────────────┼────────┤  127.0.0.1:5433           │
└─────────────────────────────────────────────────────┘  text  └───────────────────────────┘
```

Video files **never pass through the VPS**: the personal machine processes them and writes only text (transcript, summary, OCR text, scene log, links) to Postgres on the VPS. See [Running on a VPS](#running-on-a-vps).

Summaries are written in English (change `SUMMARY_LANGUAGE` in the *Prepare input* node of workflow 1). Scene descriptions are in English too (edit the prompt of *Describe frames* in workflow 2); scene logs made before 2026-12-18 are in Vietnamese, so the agent searches with keywords in both languages. The agent answers in the user's language; prompts and code are in English.

## How the flows work

Workflows 1 and 2 fill the database, and workflow 3 answers questions from it. The command line is a second way in for video files and does not go through n8n.

```mermaid
flowchart LR
    yt(["YouTube link"])
    file(["Video file"])
    wf1["Workflow 1<br/>transcript + summary"]
    wf2["Workflow 2<br/>scene log + links"]
    cli["Command line<br/>ingest_video.py"]
    db[("Postgres<br/>livestream")]
    wf3["Workflow 3<br/>Q&A chat"]
    user(["You"])

    yt --> wf1
    file --> wf1
    wf1 --> db
    wf1 -. "then, if you want<br/>the picture described" .-> wf2
    wf2 --> db
    file --> cli
    cli --> db
    db -->|read-only| wf3
    wf3 <--> user
```

### Workflow 1: ingest a video

```mermaid
flowchart TD
    form(["Form: link or file path, language"])
    audio["Your machine: transcribe_server.py<br/>gets the audio (yt-dlp for YouTube)"]
    whisper["Your machine: Whisper<br/>transcribes it"]
    check{"Job finished?<br/>checked every 15 s, up to 6 hours"}
    split["Split into 20-minute sections"]
    sections["AI model: summarize each section"]
    overall["AI model: overall summary"]
    db[("livestreams")]
    stop(["Stop and show the error"])

    form --> audio
    audio --> whisper
    whisper --> check
    check -->|"not yet"| check
    check -->|failed| stop
    check -->|done| split
    split --> sections
    sections -->|"rate limit or network error:<br/>wait 1 minute, retry"| sections
    sections --> overall
    overall -->|"same retry"| overall
    sections -->|"other error, or<br/>20 failed rounds"| stop
    overall -->|"same"| stop
    overall --> db
```

### Workflow 2: describe the picture

Run it after workflow 1, with the same link or path.

```mermaid
flowchart TD
    form(["Form: same link or path, detail"])
    lookup{"Video in the database?"}
    frames["Your machine: transcribe_server.py<br/>picks the frames that changed"]
    group["Take the next 10 frames"]
    model["AI model: describe the frames"]
    check{"Valid reply?"}
    more{"More frames?"}
    db[("video_scenes<br/>video_links")]
    clean["Delete the frames"]
    stop(["Stop and show the error"])

    form --> lookup
    lookup -->|no| stop
    lookup -->|yes| frames
    frames -->|failed| stop
    frames -->|ready| group
    group --> model
    model --> check
    check -->|"no: wait 20 s,<br/>up to 3 attempts"| model
    check -->|"still no: delete the frames"| stop
    check -->|yes| more
    more -->|yes| group
    more -->|no| db
    db --> clean
```

### Workflow 3: ask questions

```mermaid
flowchart LR
    user(["You"])
    agent["Livestream assistant"]
    model["AI model"]
    memory["Conversation memory<br/>last 10 exchanges"]
    subgraph tools["9 read-only Postgres tools"]
        find["Find the video<br/>find_by_date, find_by_title, list_recent"]
        speech["What was said<br/>read_transcript"]
        picture["What was shown<br/>search_scenes, read_scene_log,<br/>search_screen_text, list_links"]
        moment["Both at one moment<br/>read_moment"]
    end
    db[("Postgres")]

    user -->|question| agent
    agent -->|"answer with timestamps"| user
    agent <--> model
    agent <--> memory
    agent <--> tools
    tools <--> db
```

### Command line: a video file without n8n

`ingest_video.py` does everything in one run and is the only way to get on-screen text (OCR). It uses Gemini for the summary and the scene log by default; see [extractor/README.md](extractor/README.md).

```mermaid
flowchart TD
    file(["Video file"])
    info["Save date, title and language"]
    whisper["Whisper transcribes it"]
    summary["Gemini: summary"]
    ocr["OCR: on-screen text"]
    scenes["Gemini watches the video: scene log<br/>(or a model in LM Studio)"]
    db[("Postgres")]

    file --> info --> whisper --> summary --> ocr --> scenes
    info -.-> db
    summary -. "transcript + summary" .-> db
    ocr -. "text + links" .-> db
    scenes -. "scenes + links" .-> db
```

---

## What to install first

kiroku-ask runs on Windows 10/11, Linux and Macs with Apple Silicon. Intel Macs are not supported.

n8n and Postgres only need [Docker](https://docs.docker.com/get-started/get-docker/) with Compose, so that is all a VPS has to have. The machine that transcribes the videos also needs Python 3.10 or newer and ffmpeg:

**Windows** (PowerShell)

```powershell
winget install Git.Git
winget install Python.Python.3.12
winget install Gyan.FFmpeg
```

Open a new PowerShell window afterwards so it finds the new programs.

**Mac with Apple Silicon** ([Homebrew](https://brew.sh))

```bash
brew install git python ffmpeg
```

**Linux** (Ubuntu/Debian)

```bash
sudo apt install git ffmpeg python3-venv
```

## 1. Start

The same commands work in PowerShell and in a Mac or Linux terminal, except that Windows uses `python` instead of `python3`:

```bash
git clone https://github.com/minh1997/kiroku-ask.git
cd kiroku-ask
cp .env.example .env
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Paste the key it prints into `N8N_ENCRYPTION_KEY` in `.env` and change the passwords there. Then start the containers:

```bash
docker compose up -d
docker compose logs postgres
```

On the first start the log contains `Created database livestream.`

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
ssh -N -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes -L 5433:127.0.0.1:5432 user@VPS_IP
```

Local port `5433` avoids clashing with a Postgres that may already run on the personal machine. Then:

```bash
export PG_DSN='postgresql://livestream_app:PASSWORD@127.0.0.1:5433/livestream'
```

On Windows, OpenSSH ships with Windows 10/11, so the `ssh` command works in PowerShell. Set the variable with:

```powershell
$env:PG_DSN = 'postgresql://livestream_app:PASSWORD@127.0.0.1:5433/livestream'
```

A tunnel drop does not lose work: `ingest_video.py` only opens a Postgres connection **after** each step has finished, writes + commits and closes right away, and retries 3 times if the connection is lost. Just reopen the tunnel while it waits. For a tunnel that reconnects by itself, use `autossh -M 0 -N -o ServerAliveInterval=30 -L 5433:127.0.0.1:5432 user@VPS_IP`.

### c) Alternatives to the SSH tunnel

| Option | When | Notes |
|---|---|---|
| **SSH tunnel** (default) | You can already SSH into the VPS | Nothing to install; open the tunnel each time you ingest. |
| **Tailscale / WireGuard** | Your home IP changes, or you want an always-on link | Install on both the VPS and the personal machine. Bind Postgres to the VPS's Tailscale IP, e.g. `"100.x.y.z:5432:5432"` (never `0.0.0.0`), then `PG_DSN=...@100.x.y.z:5432/...`. Tailscale must be up before Docker, otherwise Postgres cannot bind that IP. |
| **Expose port 5432 to the Internet** | Not recommended | Mandatory: firewall allowlist with only your IP, TLS on Postgres and `sslmode=verify-full` in `PG_DSN`, strong passwords. Bots scan port 5432 constantly. |

## 2. Bring your own key (BYOK)

The workflows come without any API key. You add your own in n8n, and the provider bills you directly. n8n encrypts the keys with `N8N_ENCRYPTION_KEY` and stores them in your Postgres. Transcription needs no key because Whisper runs on your machine.

Each step has its own model node, so you can mix providers, for example a cheap model for the section summaries and a stronger one for the chat:

| Workflow | Node | The model must | What the provider receives |
|---|---|---|---|
| 1 | `Section summary model` | handle text | The title and the transcript, 20 minutes at a time |
| 1 | `Overall summary model` | handle text | The title and the section summaries |
| 2 | `Vision model` | accept images | The title and still frames from the video |
| 3 | `Assistant model` | support tool calling | Your questions, plus the summaries, transcripts and scene logs the tools look up |

The four model nodes are set to OpenAI's `gpt-5-mini`, so one OpenAI key (platform.openai.com) is enough to run all three workflows.

The optional command line `ingest_video.py` uses a Gemini key (aistudio.google.com → Get API key), read from an environment variable; see `extractor/README.md`.

### Use another provider

Delete the model node and connect the chat model node of your provider in its place, such as Google Gemini, Anthropic, OpenRouter, Mistral, DeepSeek, Groq, Azure OpenAI or AWS Bedrock. Then select your credential and a model in it.

### Use a local model or an OpenAI-compatible server

For Ollama, connect n8n's Ollama Chat Model node as above. LM Studio and other servers that offer the OpenAI API work with the existing nodes:

1. Create an **OpenAI** credential. Set *Base URL* to the server's address and *API Key* to its key, or to any text if it does not check keys. n8n runs in Docker, so LM Studio on the same Mac or Windows machine is `http://host.docker.internal:1234/v1`.
2. Select that credential in the existing model node and enter the model's name as the server lists it.
3. Leave *Use Responses API* off. It is already off in these workflows, but n8n turns it on in a new OpenAI node, and LM Studio then answers `400 Required`.

With Whisper and local models in all four nodes, the workflows send nothing to an AI provider. Small local models can struggle with the tool calls in workflow 3, so test that one first.

## 3. Create credentials in n8n (Overview → Credentials → Create)

| Suggested name | Credential type | Settings |
|---|---|---|
| OpenAI | **OpenAI** | API key (for another provider, create its credential type instead; see section 2) |
| Postgres livestream (write) | **Postgres** | Host `postgres` · Database `livestream` · User `livestream_app` · Password `LIVESTREAM_APP_PASSWORD` · Port 5432 · SSL disable |
| Postgres livestream (read) | **Postgres** | Same, but User `livestream_reader` · Password `LIVESTREAM_READER_PASSWORD` |

The host is `postgres` (the service name in docker-compose), **not** `localhost`.

## 4. Import the workflows

Workflows → **Import from File** → pick each file in `workflows/`, then assign credentials to the nodes:

**Workflow 1 – Ingest with local transcription**

- `Section summary model`, `Overall summary model` → OpenAI, or the provider you chose
- `Save to Postgres` → Postgres livestream (**write**)
- The local nodes need no credential. They call `http://host.docker.internal:8765` (set in the *Prepare input* node).

**Workflow 2 – Visual analysis with an n8n AI agent**

- `Look up video`, `Save scenes & links` → Postgres livestream (**write**)
- `Vision model` → OpenAI, or the provider you chose

**Workflow 3 – Q&A chat**

- `Assistant model` → OpenAI, or the provider you chose
- 9 Postgres tools → Postgres livestream (**read**): `find_by_date`, `find_by_title`, `read_transcript`, `list_recent`, `search_scenes`, `read_scene_log`, `read_moment`, `search_screen_text`, `list_links`

Set the workflows you use to **Active**. Workflows 1 and 2 need n8n and the local service on the same machine; on a VPS they only work if you forward the service's port to the VPS.

## 5. Usage

**Ingest a video (workflow 1):** the first time, install the service by following section 2 of [extractor/README.md](extractor/README.md#2-install). Then start it from the `kiroku-ask` folder and leave it running.

Windows (PowerShell):

```powershell
cd extractor
.venv\Scripts\Activate.ps1
python transcribe_server.py
```

Mac:

```bash
cd extractor
source .venv/bin/activate
python transcribe_server.py
```

Linux, where the service has to listen on the Docker bridge address so that n8n can reach it:

```bash
cd extractor
source .venv/bin/activate
python transcribe_server.py --host 172.17.0.1
```

With an NVIDIA GPU on Linux, run the `export LD_LIBRARY_PATH` line from that section before the last command.

Then open the workflow 1 form, choose the language actually spoken (`vi`, `en`, `ja`, or `ja+en` for videos that switch between Japanese and English) and paste a YouTube link, or a file path on that machine such as `~/Movies/live.mp4` or `C:\Users\you\Videos\live.mp4` (without the quotation marks that *Copy as path* adds on Windows). n8n checks on the job every 15 seconds (for up to 6 hours). How long transcription takes depends on the chip and the Whisper model; `whisper-large-v3-turbo` is several times faster than `large-v3`. The transcript is summarized in 20-minute sections, then as a whole, and saved to `livestreams`.

- Leave *Stream date* empty → it is taken from the actual start time on YouTube (or the file's date), converted to Vietnam time. Enter a date to override it (useful when a stream runs past midnight).
- Follow progress in the **Executions** tab.
- Ingesting the same video again **updates** the existing row instead of creating a duplicate.

**Visual analysis (workflow 2):** after ingesting the video with workflow 1, keep the service running and paste the same link or file path into the workflow 2 form. The service only picks the frames (at most one every 3 seconds, only those that changed) and keeps them; n8n sends them, 10 at a time, to the **Describe frames** agent, so the model and the wording are chosen in n8n.

- **Vision model** can be any chat model that accepts images (see [section 2](#2-bring-your-own-key-byok)). Its timeout is set to 10 minutes for slow local models.
- Edit the prompt and the system message in the agent. Keep the JSON keys of the system message: the **Check reply** node reads them, tidies the scenes, and asks again (3 attempts, 20 seconds apart) when the reply is not valid JSON or the model fails.
- Each group of 10 frames is one step you can open under Executions. The frames are deleted from the service when the workflow finishes or gives up; n8n keeps its copy with the execution (roughly 0.5–1.5 MB per group at **High** detail, an estimate) until executions are pruned after 14 days.
- Only still frames are sent to the model: it sees no motion and hears no sound, so timestamps can be off by about 3 seconds and short shots can be missed.
- Running it again for a video replaces its scene log; links found by OCR are kept.

**Command line for local files (optional)**, if you also want on-screen text (OCR): see `extractor/README.md`. One command does all 4 steps:

```bash
cd extractor
python ingest_video.py ~/videos/live-10-11.mp4 --date 2026-11-10 --title "Live 10/11"
```

**Q&A:** open workflow 3 → **Open chat**. Examples (ask in Vietnamese or English):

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

- **Change model:** see [section 2](#2-bring-your-own-key-byok). A small model (gpt-5-mini, Gemini Flash…) is enough for section summaries; the overall summary, the assistant and the frame descriptions may use a stronger one.
- **Section length:** change `CHUNK_MS` in the *Split into 20-minute sections* node (default 20 minutes).
- **Summary language:** `SUMMARY_LANGUAGE` in the *Prepare input* node of workflow 1 (default `English`; e.g. `Vietnamese`, `Japanese`).
- **Prompts:** edit them directly in *Summarize each section*, *Overall summary*, *Describe frames* and the System Message of *Livestream assistant*.
- **Auto-ingest new livestreams:** add a workflow with a *Schedule Trigger* + YouTube Data API (`search?channelId=…&eventType=completed&type=video`) to find new streams and call workflow 1 (change its form trigger to an *Execute Workflow Trigger*, or call it through a Webhook).

## 7. Cost & accuracy of the visual analysis

- Workflow 2 sends at most one frame every 3 seconds, and only frames that changed, so a video that changes little costs little. Measured with a strong cloud model on a fast-cut 720p video: about 25,000 tokens per minute of video at **High** detail.
- To read **links in the address bar** or small text on slides, choose **High** detail. **Low** is enough for questions about clothing, colours and objects, at about half the tokens.
- The cost is paid **once** at analysis time; Q&A afterwards only reads Postgres, so it is very cheap.
- AI-written timestamps may be a few seconds off; the YouTube link in the answer lets you check quickly.

**When do you need a vector database (pgvector)?** Only when the question **does not say which video** — e.g. "which video ever talked about product X?" — or to search by an example image. Asking by date or by title is faster and more accurate with SQL as it is now, because the agent reads all the data of that video rather than a few retrieved fragments.

If you need it later, switch the Docker image to `pgvector/pgvector`, add a vector column to the existing tables and add one search tool — nothing has to be rebuilt.

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Postgres says `password authentication failed` | Changing passwords in .env **after** the first start has no effect — change them with `ALTER USER … PASSWORD …` or delete the volume (loses data). |
| The agent says the stream has no visual analysis | Run workflow 2 for that video. |
| `extractor` cannot connect to Postgres | Is the SSH tunnel still running? Does `PG_DSN` use the tunnel's local port (`5433`)? Try `psql "$PG_DSN" -c 'select 1'`. |
| n8n is not reachable on the domain | Does DNS point at the VPS, are ports 80/443 open, did you start with `--profile https`? See `docker compose logs caddy`. |
| Workflow 1 or 2: `the service is not reachable at http://host.docker.internal:8765` | `transcribe_server.py` is not running, or listens on another port. Check `curl http://localhost:8765/health`. On Linux, start it with `--host 172.17.0.1` and check `curl http://172.17.0.1:8765/health` instead. |
| Transcription is very slow and the service prints `GPU not available` | Whisper cannot load the NVIDIA libraries and runs on the CPU. Install cuBLAS and cuDNN as described in section 2 of `extractor/README.md`. |
| Workflow 2: `Video not found in the database` | Ingest the video first, and enter the same link or file path. |
| Workflow 2: `Picking frames failed: ... running older code` | Stop `transcribe_server.py` (Ctrl+C) and start it again. |
| Workflow 2: `Describing request n/m ... failed 3 times: the model failed: ...` | The chat model's credential, model name or server is wrong, or it hit a rate limit. Fix it and run the workflow again; nothing was saved. |
| Workflow 2: `... failed 3 times: no scene JSON in the reply` | The model does not follow the JSON format: try a stronger model, or check that the system message still describes the JSON keys. |
| Workflow 1: `File not found on the machine running the transcription service` | The path is resolved on the machine running the service, not inside Docker. Use an absolute path (`~/...` works), without quotation marks. |
| Workflow 1: `Unsupported language: ja+en` | The transcription service is running older code. Stop it (Ctrl+C) and start it again. |
| Parts of the transcript are missing or make no sense | The wrong language was chosen, or the video mixes languages → ingest it again with the right one (`ja+en` for Japanese and English). |
| Workflow 1: `Rate limit reached` / `at capacity` while summarizing | Sections are summarized one at a time; failed ones are tried again every minute, up to 20 rounds. If it still fails, run the workflow again later with the same link and language: the transcript is kept on disk, only the summary is redone. |
| Workflow 1: `Could not summarize section ...` | A permanent error (wrong key, unknown model). Fix the model node, then run the workflow again; the transcript is kept. |
| Workflow 1: `still active after 6 hours` (or `still queued`) | Very long video, a slow CPU-only backend, or other jobs ahead in the queue. Raise the `1440` limit in *Local job finished?* or use a smaller Whisper model. |
| Workflow 1: `the service was restarted while the job was running` | Jobs live in the service's memory. Run the workflow again. |
| The agent does not use `search_screen_text` | That video has no OCR data (`ocr_at` is empty). Only `ingest_video.py` reads on-screen text. |
| A tool returns nothing although data exists | Check the `stream_date` column (Vietnam time) — a 6 a.m. stream in Vietnam is the previous day in UTC; the workflow converts this automatically. |

**Back up the livestream data:**

```bash
docker compose exec postgres pg_dump -U livestream_app -f /tmp/livestream_backup.sql livestream
docker compose cp postgres:/tmp/livestream_backup.sql .
```

Keep `N8N_ENCRYPTION_KEY`: without it n8n cannot decrypt the stored credentials.
