# Endarr Deployment

Endarr runs as a single Docker container. You can place it behind any reverse proxy (such as Traefik, nginx, Caddy) or expose it directly.

## Docker Compose Example

Multi-architecture Docker images (`linux/amd64` and `linux/arm64`) are published to GitHub Container Registry. Use the following setup

to pull the image:

```yaml
services:
    endarr:
        image: ghcr.io/onaforeignshore/endarr:latest
        container_name: endarr
        restart: unless-stopped
        ports:
            - '7070:7070'
        volumes:
            - /path/to/config.yaml:/app/config.yaml:ro
            - ./data/:/data
        environment:
            - LOG_LEVEL=INFO
            - LOG_COLOR=true
            - ENDARR_DATA_DIR=/data
```

> If you prefer to run Endarr behind a reverse proxy, configure it to forward traffic to port `7070`. Endarr does not require any special reverse-proxy settings.

## Configuration File (`config.yaml`)

Create a configuration file (you can start from the [config.sample.yaml](config.sample.yaml) provided in the repository).
The file can be placed anywhere; adjust the volume mount above to point to its actual location.

## API Key (First Boot)

On first start, Endarr generates a secure random API key and prints it to the container log:

```bash
docker logs endarr | grep "Generated new API key"
```

Paste this key into the WebUI when prompted (it is stored in your browser's local storage).
Use the same key in the webhook URLs you configure in your *Arr apps. You can rotate the key at any time from **Settings → General**.

> **Note:** There is intentionally no unauthenticated endpoint that returns the API key. If you lose it, delete the `webhook_key` line from `config.yaml` and restart the container to generate a new one.

## Webhook Setup in \*Arr

In each \*Arr (Radarr, Sonarr, Lidarr), add a webhook:

- Name: `Endarr`
- URL: `http://endarr:7070/arr?apikey=your-secret-key`
- Events: `On Grab`, as well as `On Download` or `On File Import`

## TLS

Endarr listens on plain HTTP by default. Either terminate TLS at your reverse proxy (recommended), or mount certificates and set the environment variables (both are required):

```yaml
environment:
    - ENDARR_TLS_CERT=/certs/fullchain.pem
    - ENDARR_TLS_KEY=/certs/privkey.pem
volumes:
    - ./certs:/certs:ro
```

## Reverse Proxy Notes

Endarr's CSRF protection compares the browser's `Origin` header against the `Host` header. Your reverse proxy must forward the original host:

- **nginx**: `proxy_set_header Host $host;`
- **Traefik / Caddy**: pass-through by default, no action needed.

If UI saves fail with `403 Cross-origin request rejected`, this header is being rewritten.

The container includes a healthcheck that polls `/health` every 30 seconds.

## Notes

- For production, generate a strong, unique `webhook_key`.
- Multiple download clients can be configured; each has its own watchdog.
- The multi-architecture image automatically selects the correct variant for your system.
