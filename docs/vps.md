# Running on a VPS

A VPS keeps n8n and the chat online all the time. It only needs Docker with Compose. The videos are still processed on your personal machine, which has the GPU:

```
┌──────────── VPS (always on, no GPU) ───────────────┐        ┌─ Personal machine (GPU) ──┐
│  Caddy :443 ──► n8n 127.0.0.1:5678                  │        │  extractor/ingest_video.py│
│                  │                                  │  SSH   │  Whisper · OCR · ffmpeg   │
│                  ▼                                  │ tunnel │                           │
│             Postgres 127.0.0.1:5432  ◄──────────────┼────────┤  127.0.0.1:5433           │
└─────────────────────────────────────────────────────┘  text  └───────────────────────────┘
```

Video files **never pass through the VPS**. The personal machine processes them and writes only text (transcript, summary, OCR text, scene log, links) to Postgres on the VPS.

Workflows 1 and 2 need n8n and `transcribe_server.py` on the same machine. With n8n on a VPS they only work if you forward the service's port (8765) to the VPS. `ingest_video.py` and workflow 3 work without that.

Follow steps 2 and 3 of the [quick start](../README.md#2-start-n8n) on the VPS, but set up HTTPS as below before you run `docker compose up -d`.

## n8n behind HTTPS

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

If nginx/Caddy is already installed on the VPS, drop `--profile https`, point that proxy at `127.0.0.1:5678` and enable WebSocket, which the n8n editor needs.

## SSH tunnel to Postgres

`ingest_video.py` on your personal machine writes to Postgres on the VPS through a tunnel. On the personal machine, open a separate terminal and leave it running while you ingest:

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

## Alternatives to the SSH tunnel

| Option | When | Notes |
|---|---|---|
| **SSH tunnel** (default) | You can already SSH into the VPS | Nothing to install; open the tunnel each time you ingest. |
| **Tailscale / WireGuard** | Your home IP changes, or you want an always-on link | Install on both the VPS and the personal machine. Bind Postgres to the VPS's Tailscale IP, e.g. `"100.x.y.z:5432:5432"` (never `0.0.0.0`), then `PG_DSN=...@100.x.y.z:5432/...`. Tailscale must be up before Docker, otherwise Postgres cannot bind that IP. |
| **Expose port 5432 to the Internet** | Not recommended | Mandatory: firewall allowlist with only your IP, TLS on Postgres and `sslmode=verify-full` in `PG_DSN`, strong passwords. Bots scan port 5432 constantly. |
