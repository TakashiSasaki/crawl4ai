# Existing Crawl4AI deployment

These are local observations from 2026-10-31. Inspect current configuration and
health before acting; do not treat the recorded version/UID as universal.

## Ownership and entrypoints

- Service directory: `/home/ubuntu/crawl4ai-service/`.
- Versioned backend source: `/data/crawl4ai-mcp/main/deploy/backend/` contains
  Compose, an empty `.env.example`, the native verification script/input and
  observed upstream image identity. Runtime copies remain in the service
  directory: `docker-compose.yml` and `verify.py`. Keep these copies aligned.
  Secrets, logs, cached data and evidence remain outside Git. The original
  inactive SSE relay is preserved in the repository's `legacy/` directory.
- Container: `crawl4ai`, official v0.9.6 ARM64 image. Compose pins the manifest digest recorded in `deploy/backend/upstream-image.json`.
- REST: `http://127.0.0.1:11235`, SSE: `/mcp/sse`.
- Cache bind: `/home/ubuntu/.crawl4ai_cache` to
  `/home/appuser/.crawl4ai`; SQLite: `crawl4ai.db`.
- Observed application UID/GID: 999/999. Cache directory owner: 999:1001,
  mode 2770; supplementary group 1001 is configured. Cache files, including
  SQLite auxiliary files, need write access for UID 999.
- `.env` contains API token and signing secret; `.mcp-authorization` contains
  the full Bearer header value. Both are private, ignored files. Token rotation
  must keep the header file synchronized and reload the affected processes.

## Direct HTTP alongside the ChatGPT tunnel

Added 2026-11-03. Other agents connect to
`https://crawl4ai.moukaeritai.work/mcp` using Streamable HTTP. ChatGPT retains
its original tunnel, profile, poller and stdio target below. Both paths use the
same backend container and cache. The common facade additionally retains complete
document snapshots and generated artifacts; see the HTTP reference for that
separate, ubuntu-owned storage.

Source: `/data/crawl4ai-mcp/main`, shared Git storage `.bare` in its parent.
Supervisor: `crawl4ai-mcp-http.service` (systemd user service), loopback
`127.0.0.1:8784`. Caddy imports the tracked `deploy/Caddyfile`. Read
[direct-http.md](direct-http.md) for operation, access policy, verification and
rollback. Deploying facade code requires only the HTTP service reload. Replacing
the stdio bridge requires restarting the existing tunnel when dispatcher active
is zero; it does not require a new tunnel ID or profile.

## Tunnel runtime

The profile `/home/ubuntu/.config/tunnel-client/crawl4ai.yaml` is authoritative
for the current tunnel ID and runtime key reference. Do not copy another app's
ID, create a replacement tunnel, or duplicate its poller.

Owner: systemd user service `tunnel-client@crawl4ai.service`, using the existing
`~/.config/systemd/user/tunnel-client@.service` template. User linger was enabled.
The stdio target is `/usr/bin/python3
/home/ubuntu/crawl4ai-service/sse_stdio_bridge.py` (one command).
Since the 2026-11-04 agent improvements, this historical filename contains the
tracked `stdio_http_bridge.py`, which relays JSON-RPC to
`http://127.0.0.1:8784/mcp` using Python's standard library. The common facade
reads `.mcp-authorization` and supplies upstream SSE authentication. Keep the
bridge synchronized from its owning repository, not from copied code in a skill.
This profile enabled
`mcp.stdio_send_initialized_notification`; retain only when supported and needed
by the installed client and downstream initialization lifecycle.

Runtime paths:

- Health URL file: `~/.local/state/tunnel-client/health/crawl4ai.url`.
- Log: `~/.local/state/tunnel-client/logs/crawl4ai.log`.
- Health routes: `/healthz`, `/readyz`, `/health?details=true`, `/health/mcp`.

Inspect active dispatches before a restart. Stop the owning tunnel first if
replacing the container invalidates its SSE session; wait for backend readiness
before starting the tunnel again. Verify polling and a useful MCP call afterward.
An enabled unit and linger establish configuration, not proof of a tested reboot.

## Useful local checks

```sh
sudo docker compose -f /home/ubuntu/crawl4ai-service/docker-compose.yml config --quiet
sudo docker inspect crawl4ai --format '{{.State.Health.Status}}'
curl --fail http://127.0.0.1:11235/health
systemctl --user status tunnel-client@crawl4ai.service --no-pager
/home/ubuntu/.local/bin/tunnel-client doctor --profile crawl4ai --explain
python3 /home/ubuntu/crawl4ai-service/verify.py
```

The last command is the installed copy of `deploy/backend/verify_backend.py`.
It exercises REST and direct SSE, writes files under `verification/`, and is not
evidence of a ChatGPT call. To run from the Git source, set
`CRAWL4AI_SERVICE_DIR=/home/ubuntu/crawl4ai-service`; optionally point
`CRAWL4AI_VERIFY_DIR` at an ignored private evidence directory. It uses an existing
output-directory crawl-request.json or falls back to the tracked SDK-generated
input. Regenerate that input only if the installed SDK makes it incompatible.

For SQLite checks run Python inside the container as the application UID, not
the host user. After permission repairs, confirm a new cache write and the
stored URL/content, not merely file existence. Host-side `mode=ro` inspection
created UID 1001 `crawl4ai.db-wal` and `crawl4ai.db-shm` in this session; ownership
repair and a connection restart restored application writes.

## Acceptance evidence

`verification/` holds local checks, bridge checks, deployment state, tunnel
doctor/health snapshots and `chatgpt-acceptance.json`. Do not promote an old
snapshot to current health or add private credentials to evidence.

The user supplied screenshots of the installed ChatGPT plugin and a successful
`md` / `fit` call for Yahoo! JAPAN. Matching backend URL fetch and tunnel response
delivery were observed, followed by a successful cache write after the ownership
repair. This establishes that flow at that time; it does not verify every exposed
tool. In the inspected v0.9.5 implementation `ask` retrieves bundled code/docs
with BM25, without calling an LLM.

The 2026-11-04 facade acceptance also included actual calls through the connected
Crawl4ai plugin, correlated with the existing tunnel's initialized server and
dispatch/delivery state. A Matsuyama Markdown result reported 424,954 total
characters, returned 10,000 and set has_more=true; PDF returned a download URL,
31,939-byte size and page_count=1 without Base64. These are dated observations,
not permanent size/content expectations. Private summaries are in the facade
repository's ignored `verification/agent-connected-plugin-acceptance.json`,
`agent-final-tunnel-state.json` and `agent-restart-acceptance.json`.
The restart check confirmed that saved document IDs, the artifact signing key
and the same protected download URL survived an HTTP service restart.
