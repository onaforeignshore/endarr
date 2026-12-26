# Endarr

Torrent Lifecycle Manager for the \*Arr Ecosystem

## About

Endarr sits between your \*Arr suite (Radarr, Sonarr, Lidarr) and your download client. It tracks every torrent from grab to deletion, enforces your seeding-policy rules, handles upgrades, blocks malicious files, and gives you a clean dashboard to monitor everything.

Endarr runs as a single Docker container and works with any download client (qBittorrent, Transmission, Deluge, rTorrent, uTorrent, Flood).

> **⚠️ Important Notice**
>
> This project was created with the assistance of artificial intelligence (AI). While every effort has been made to ensure the code is functional and safe, you use this software **at your own risk**. If you do not agree with this development approach, or are not comfortable with AI‑generated code, please do not use Endarr.

## Features

- Tracks torrents from the moment they are grabbed until they are deleted
- Enforces flexible seeding policies – calculated condition lists (ratio, seed time, idle timeout, availability, upload amount, minimum seeders) with any/all logic
- Supports multiple instances of the same ARR type (e.g., two Radarr instances) with unique client IDs
- Automatically handles upgrades when a better release is imported
- Detects and blocks dangerous file extensions (`.exe`, `.scr`, `.lnk`)
- Protects torrents you don’t want deleted (by tag, category, or tracker domain)
- Supports six download clients – not just qBittorrent
- Handles ignored (unmatched) torrents with manual claim and Arr queue fallback
- Deletes torrents stuck at 0% progress with a configurable zero-progress timeout
- Responsive WebUI with a mobile-friendly navigation drawer
- WebUI dashboard for monitoring torrents, grabs, downloads, and blacklist
- Built‑in configuration validation and issue reporting

## Quick Start

**Prerequisites**

- A running \*Arr suite (Radarr, Sonarr, Lidarr) and a download client.
  They can be containers, native installs, or a mix – Endarr just needs to be able to reach them over the network.

**Docker Compose**

Create a `docker-compose.yml`:

```yaml
services:
    endarr:
        image: ghcr.io/onaforeignshore/endarr:latest
        container_name: endarr
        restart: unless-stopped
        ports:
            - '7070:7070'
        volumes:
            - ./config.yaml:/app/config.yaml:ro
            - ./data:/data
```

Start the container, then open the WebUI at `http://localhost:7070`.
On first run you’ll be shown a one‑click setup to generate your API key.

> If you run Endarr behind a reverse proxy (nginx, Traefik, Caddy, etc.), configure it to forward traffic to port `7070` — that’s all Endarr needs.

## Documentation

The full user guide is available on the **[GitHub Wiki](https://github.com/onaforeignshore/endarr/wiki)**.

## Security Model

- **API key**: on first boot Endarr generates a secure random API key and prints it to the container log. Retrieve it with `docker logs endarr` and paste it into the WebUI when prompted. The key is required by all `/api/v1` endpoints and by `/arr` webhooks, and is never served over HTTP without authentication.
- **Secrets are never returned to the browser**: `*Arr` API keys and download client passwords are redacted in API responses; the UI sends a sentinel back and the server substitutes the stored value.
- **CSRF protection**: state-changing requests with a mismatching `Origin` header are rejected.
- **TLS**: run Endarr behind a reverse proxy with HTTPS, or set `ENDARR_TLS_CERT`/`ENDARR_TLS_KEY` to enable TLS directly in the container.

For production deployments, put Endarr on a trusted network and keep the API key secret. See `deployment.md` for details.

## License

Endarr is licensed under the [GNU General Public License v3.0](LICENSE).

## A personal note

I built Endarr because I wanted something lightweight to manage my torrents without
having to clean up completed downloads by hand. The existing tools I tried felt
heavier than I needed for daily use, so I started this as a small personal project.

As it grew, I realised others might find it useful too — so I’m sharing it here.
I’m a hobbyist, not a professional developer, and I’ve used AI to help me along
the way. If that doesn’t sit right with you, no hard feelings — just skip this one
and move on.
