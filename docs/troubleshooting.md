# Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Postgres says `password authentication failed` | Changing passwords in .env **after** the first start has no effect. Change them with `ALTER USER … PASSWORD …` or delete the volume (loses data). |
| The agent says the stream has no visual analysis | Run workflow 2 for that video. |
| `extractor` cannot connect to Postgres | Is the SSH tunnel still running? Does `PG_DSN` use the tunnel's local port (`5433`)? Try `psql "$PG_DSN" -c 'select 1'`. |
| n8n is not reachable on the domain | Does DNS point at the VPS, are ports 80/443 open, did you start with `--profile https`? See `docker compose logs caddy`. |
| Workflow 1 or 2: `the service is not reachable at http://host.docker.internal:8765` | `transcribe_server.py` is not running, or listens on another port. Check `curl http://localhost:8765/health`. On Linux, start it with `--host 172.17.0.1` and check `curl http://172.17.0.1:8765/health` instead. |
| Transcription is very slow and the service prints `GPU not available` | Whisper cannot load the NVIDIA libraries and runs on the CPU. Install cuBLAS and cuDNN as described in [section 2 of extractor/README.md](../extractor/README.md#2-install). |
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
| A tool returns nothing although data exists | Check the `stream_date` column (Vietnam time): a 6 a.m. stream in Vietnam is the previous day in UTC; the workflow converts this automatically. |

## Back up the livestream data

```bash
docker compose exec postgres pg_dump -U livestream_app -f /tmp/livestream_backup.sql livestream
docker compose cp postgres:/tmp/livestream_backup.sql .
```

Keep `N8N_ENCRYPTION_KEY`: without it n8n cannot decrypt the stored credentials.

## Update an older database

On the first start, `docker compose logs postgres` shows `Created database livestream.`

The scripts in `init-db/` **only run the first time**, while the Postgres volume is empty. If you already have an older volume, run them by hand:

```bash
docker compose exec postgres bash /docker-entrypoint-initdb.d/01-livestream.sh   # only if the livestream database does not exist yet
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d livestream -f /docker-entrypoint-initdb.d/02-visual-log.sql'
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d livestream -f /docker-entrypoint-initdb.d/03-local-video.sql'
```

Scripts 02 and 03 are safe to run any number of times.
