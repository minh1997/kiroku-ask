# kiroku-ask

**Ask your video recordings anything.** *Kiroku* (記録) is Japanese for "record". kiroku-ask turns YouTube videos, livestreams and video files into a timestamped record of what was said and shown, and lets you chat with it:

- "What was yesterday's stream about?"
- "In the lipstick video, when does the red shirt appear?"
- "Which links were opened in this video?"

Every answer carries a `[hh:mm:ss]` timestamp, and for YouTube videos a link that jumps to that second.

Whisper transcribes the video on your own machine. n8n sends the text, and still frames if you want the picture described, to the AI model you choose, and keeps the results in Postgres.

## Demo

<!-- DEMO VIDEO: replace the "coming soon" line below with ONE of these.
     A) Video file: edit this README on github.com and drag the .mp4 here. GitHub inserts a link like
        https://github.com/user-attachments/assets/xxxxxxxx
        Keep it alone on its own line, with a blank line above and below, and it shows as a player.
     B) YouTube: replace VIDEO_ID (twice). Shows the thumbnail, a click opens the video.
        [![Watch the demo](https://img.youtube.com/vi/VIDEO_ID/hqdefault.jpg)](https://www.youtube.com/watch?v=VIDEO_ID)
-->

*Demo video coming soon.*

## Quick start

You need:

- a Mac with Apple Silicon, or a PC with Windows 10/11 or Linux. An NVIDIA GPU is recommended on a PC, because Whisper is much slower without one. Intel Macs are not supported.
- an OpenAI API key from platform.openai.com. For another provider or a local model, see [Bring your own key](#bring-your-own-key-byok).

### 1. Install the tools

Install [Docker](https://docs.docker.com/get-started/get-docker/) and start it. Then install Git, Python (3.10 or newer) and ffmpeg:

**Mac** ([Homebrew](https://brew.sh))

```bash
brew install git python ffmpeg
```

**Windows** (PowerShell; open a new window afterwards)

```powershell
winget install Git.Git
winget install Python.Python.3.12
winget install Gyan.FFmpeg
```

**Linux** (Ubuntu/Debian)

```bash
sudo apt install git ffmpeg python3-venv
```

### 2. Start n8n

On Windows, type `python` instead of `python3`.

```bash
git clone https://github.com/minh1997/kiroku-ask.git
cd kiroku-ask
python3 -c "import re,secrets; t=open('.env.example','rb').read(); open('.env','xb').write(re.sub(rb'=(change-me|replace-with)\S*', lambda m: b'='+secrets.token_hex(24).encode(), t))"
docker compose up -d
```

The `python3` line creates `.env` with random passwords. Keep a copy of that file: without its `N8N_ENCRYPTION_KEY`, n8n cannot decrypt the API keys you save.

Open http://localhost:5678 and create the owner account.

### 3. Connect n8n

In **Overview → Credentials**, create these three. The passwords are in `.env`.

| Name | Type | Settings |
|---|---|---|
| OpenAI | OpenAI | Your API key |
| Postgres livestream (write) | Postgres | Host `postgres`, database `livestream`, user `livestream_app`, password `LIVESTREAM_APP_PASSWORD`, port 5432, SSL disable |
| Postgres livestream (read) | Postgres | The same, but user `livestream_reader` and password `LIVESTREAM_READER_PASSWORD` |

The host is `postgres`, **not** `localhost`, because n8n runs inside Docker.

Then create a workflow, choose **Import from File** in its menu, and pick a file from the `workflows` folder. Do this for all three files, and select the credentials in these nodes:

| Workflow | OpenAI | Postgres |
|---|---|---|
| 1 | `Section summary model`, `Overall summary model` | **write**: `Save to Postgres` |
| 2 | `Vision model` | **write**: `Look up video`, `Save scenes & links` |
| 3 | `Assistant model` | **read**: all 9 Postgres tools |

Save each workflow.

### 4. Start Whisper

Open a new terminal in the `kiroku-ask` folder.

**Mac**

```bash
cd extractor
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-mac.txt deno
python transcribe_server.py
```

**Windows** (PowerShell)

```powershell
cd extractor
python -m venv .venv
Set-ExecutionPolicy -Scope Process RemoteSigned -Force
.venv\Scripts\Activate.ps1
pip install -r requirements-nvidia.txt deno
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"   # only with an NVIDIA GPU
python transcribe_server.py
```

**Linux** (with an NVIDIA GPU, do the [extra step for Linux](extractor/README.md#2-install) before the last command)

```bash
cd extractor
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-nvidia.txt deno
python transcribe_server.py --host 172.17.0.1
```

Leave this terminal open. It is ready when it prints `Transcription service on http://...`.

### 5. Add a video and ask

1. Open workflow 1 and click **Execute workflow**. In the form, paste a YouTube link or the full path of a video file, choose the language spoken in the video, and submit. The first video takes longer because Whisper downloads its model (about 3 GB).
2. To ask about what was on screen as well, do the same in workflow 2 with the same link or path.
3. Open workflow 3, click **Open chat** and ask.

If something fails, see [Troubleshooting](docs/troubleshooting.md).

### Next time

n8n starts together with Docker. You only have to start Whisper again before you add a video; the chat works without it.

| | From the `kiroku-ask` folder |
|---|---|
| Mac | `cd extractor`, `source .venv/bin/activate`, `python transcribe_server.py` |
| Windows | `cd extractor`, `Set-ExecutionPolicy -Scope Process RemoteSigned -Force`, `.venv\Scripts\Activate.ps1`, `python transcribe_server.py` |
| Linux | `cd extractor`, `source .venv/bin/activate`, `python transcribe_server.py --host 172.17.0.1` |

## Guides

| Guide | What is in it |
|---|---|
| [Using the workflows](docs/usage.md) | Form fields, example questions, prompts and summary language, token cost, Telegram |
| [Running on a VPS](docs/vps.md) | HTTPS, SSH tunnel to Postgres |
| [Troubleshooting](docs/troubleshooting.md) | Error messages, backup, updating an older database |
| [Extractor](extractor/README.md) | Whisper and GPU options, mixed-language videos, command line with OCR |

## Bring your own key (BYOK)

The workflows come without any API key. You add your own in n8n, and the provider bills you directly. n8n encrypts the keys with `N8N_ENCRYPTION_KEY` and stores them in your Postgres. Transcription needs no key because Whisper runs on your machine.

Each step has its own model node, so you can mix providers, for example a cheap model for the section summaries and a stronger one for the chat:

| Workflow | Node | The model must | What the provider receives |
|---|---|---|---|
| 1 | `Section summary model` | handle text | The title and the transcript, 20 minutes at a time |
| 1 | `Overall summary model` | handle text | The title and the section summaries |
| 2 | `Vision model` | accept images | The title and still frames from the video |
| 3 | `Assistant model` | support tool calling | Your questions, plus the summaries, transcripts and scene logs the tools look up |

The four model nodes are set to OpenAI's `gpt-5-mini`, so one OpenAI key (platform.openai.com) is enough to run all three workflows.

The optional command line `ingest_video.py` uses a Gemini key (aistudio.google.com → Get API key), read from an environment variable; see [extractor/README.md](extractor/README.md).

### Use another provider

Delete the model node and connect the chat model node of your provider in its place, such as Google Gemini, Anthropic, OpenRouter, Mistral, DeepSeek, Groq, Azure OpenAI or AWS Bedrock. Then select your credential and a model in it.

### Use a local model or an OpenAI-compatible server

For Ollama, connect n8n's Ollama Chat Model node as above. LM Studio and other servers that offer the OpenAI API work with the existing nodes:

1. Create an **OpenAI** credential. Set *Base URL* to the server's address and *API Key* to its key, or to any text if it does not check keys. n8n runs in Docker, so LM Studio on the same Mac or Windows machine is `http://host.docker.internal:1234/v1`.
2. Select that credential in the existing model node and enter the model's name as the server lists it.
3. Leave *Use Responses API* off. It is already off in these workflows, but n8n turns it on in a new OpenAI node, and LM Studio then answers `400 Required`.

With Whisper and local models in all four nodes, the workflows send nothing to an AI provider. Small local models can struggle with the tool calls in workflow 3, so test that one first.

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

<details>
<summary><b>Workflow 1:</b> ingest a video</summary>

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

</details>

<details>
<summary><b>Workflow 2:</b> describe the picture</summary>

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

</details>

<details>
<summary><b>Workflow 3:</b> ask questions</summary>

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

</details>

<details>
<summary><b>Command line:</b> a video file without n8n</summary>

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

</details>

## What is in this repository

```
kiroku-ask/
├── docker-compose.yml          # n8n + shared Postgres 16 (+ optional Caddy HTTPS for a VPS)
├── Caddyfile                   # HTTPS reverse proxy when running on a VPS
├── .env.example                # passwords and keys, copied to .env
├── init-db/
│   ├── 01-livestream.sh        # "livestream" database, 2 users, livestreams table
│   ├── 02-visual-log.sql       # video_scenes (scene log) + video_links
│   └── 03-local-video.sql      # screen_text (OCR) + columns for videos ingested from files
├── workflows/
│   ├── 1-ingest-local-transcription.json  # YouTube link or file path → local Whisper → summary
│   ├── 2-visual-analysis-agent.json       # video → frames → n8n AI agent with any chat model → scene log + links
│   └── 3-qa-chat.json                     # Q&A chat (9 Postgres tools)
├── docs/                       # usage, VPS and troubleshooting guides
└── extractor/                  # RUNS ON YOUR MACHINE (NVIDIA GPU / Apple Silicon)
    ├── transcribe_server.py    # local service that workflows 1 and 2 call
    ├── ingest_video.py         # optional command line: transcript + summary + OCR + scene log of a file
    └── README.md               # per-platform setup
```

One Postgres container holds two databases:

| Database | Used for | User |
|---|---|---|
| `n8n` | n8n's own workflows, credentials and execution history | `POSTGRES_USER` in `.env` |
| `livestream` | `livestreams` (summary + transcript), `video_scenes` (scene log), `screen_text` (OCR text), `video_links` (links) | `livestream_app` (write), `livestream_reader` (read-only) |

The chat only uses the **read-only** user, so even if the model calls a tool wrongly it cannot modify or delete data.
