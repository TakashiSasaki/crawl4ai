# Crawl4AI host and release layout

Use these paths to locate the configuration. Inspect the effective user unit
and release before drawing conclusions about the running backend. Do not
copy private configuration, credentials or live data into a checkout.

## Source and release

- Fork root on this host is `/data/crawl4ai/codex/local-enhancements`.
  Follow `/data/AGENTS.md` and `/data/crawl4ai/AGENTS.md`. The source pin is
  `v0.9.6` at `7fc14a5a715636cebb0cb1620be55b292f3db910`.
- Read `deploy/native-mcp/README.md` in that checkout for staging, isolation,
  acceptance and restore. The native recipe uses
  `integrations/mcp/deploy/rootfs/service.py`. The old paired `deploy.py`
  also handles unrelated services and is outside this switch.
- Locate `crawl4ai-mcp-http.service` and its
  `90-rootfs-release.conf` drop-in. The recipe runs the installed
  `app/.venv/bin/crawl4ai-mcp` from a unique release under
  `~/.local/share/service-rootfs/releases/crawl4ai-native-mcp/` with
  `~/.local/share/crawl4ai-runtime/` as the working directory. Verify the
  executable, working directory and dependencies remain usable without
  `/data`. Treat the staged application as immutable.
- Match `source-revision.txt`, `wheels/SHA256SUMS` and the effective build
  `0.9.6+local.<12-hex-commit>`. Do not infer deployment from a branch tip,
  a ready file or a prior screenshot.

## Writable data and dependencies

| Purpose | Native recipe |
| --- | --- |
| SDK | `CRAWL4_AI_BASE_DIRECTORY=~/.local/share/crawl4ai-runtime/sdk` with `.crawl4ai/crawl4ai.db` and its sibling content directories below it |
| Agent store | `CRAWL4AI_CONTENT_DIR=~/.local/share/crawl4ai-mcp` with `content.sqlite3`, `artifacts/` and the original 32-byte `.download-key` (mode `0600`) |
| Browser builds | `PLAYWRIGHT_BROWSERS_PATH=~/.local/share/crawl4ai-runtime/browsers/pw-1.66.0-pr-1.64.4` |

Here `~` denotes the service user's home. The recipe uses absolute paths.
Check the actual mount and permissions. Snapshot both stores consistently
before a switch. Retain hidden files, referenced bodies and matching SQLite
sidecars. Opening SQLite even with `mode=ro` can create sidecars under the
caller’s UID. Inspect using the owning worker identity. Never delete WAL or
shared-memory files as a permission fix.

For acceptance, check a prior cached body, a new cache write, an old saved
document and a previously issued URL against its expected digest. A newly
signed URL can still work after accidental key regeneration. Keep all
capability URLs out of logs and acceptance reports.

## Existing ingress

The user unit listens on `127.0.0.1:8784`. The existing Caddy site proxies
direct clients. Check its deployed imports and static root independently.
The native recipe does not replace them. See [direct-http.md](direct-http.md).

The existing `tunnel-client@crawl4ai.service` owns the ChatGPT poller.
Preserve its profile, ID and runtime credential reference. Check the active
profile's stdio command. The historical path
`~/crawl4ai-service/sse_stdio_bridge.py` can contain the HTTP relay from
`integrations/mcp/stdio_http_bridge.py`. Verify its contents before diagnosing
a transport issue. Keep the same relay during backend rollback.

Use the profile's private health URL file under
`~/.local/state/tunnel-client/health/` to check readiness and dispatcher
activity. Wait for zero active requests before any necessary relay restart.
Verify one poller and correlate a current connected call with delivery.
Use [log-analysis.md](log-analysis.md) to report untested paths explicitly.

## SSE recovery only

The old Compose materials are under `integrations/mcp/deploy/backend/`.
Inspect the pinned image and actual container worker identity before using
the retained host configuration in `~/crawl4ai-service/`. Preserve its private
authorization file and the original cache bind, historically
`~/.crawl4ai_cache` mounted at `/home/appuser/.crawl4ai`. Do not change the
container cache owner to the native service user. Check authenticated SSE
initialization and a useful tool call before relying on that backend.

The activation's `rollback/paths.json` maps numbered backups to prior paths.
Restore the previous HTTP drop-in or its prior absence, reload the user
manager, restart the HTTP unit and verify identity, data and ingress again.
The helper does not back up databases. Keep newer writes safe and consult
the release guide before restoring any data.
