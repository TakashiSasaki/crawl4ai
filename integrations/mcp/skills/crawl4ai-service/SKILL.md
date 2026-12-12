---
name: crawl4ai-service
description: Maintain or diagnose self-hosted Crawl4AI and its agent MCP facade, including service logs and ChatGPT/direct HTTP connections. Not for ordinary page retrieval.
---

# Crawl4AI Service

For this host's existing deployment, read [this-host.md](references/this-host.md)
before changing configuration. For another host, discover its actual paths and
runtime identity rather than copying the local deployment's UID or directories.
For the parallel direct Streamable HTTP endpoint, read
[direct-http.md](references/direct-http.md). ChatGPT continues to use the existing
tunnel; adding or maintaining HTTP access does not imply replacing that tunnel.
For this host's bounded Markdown, saved documents, artifact URLs and extraction
tools, use the common facade on both paths. Do not restore the native unbounded
catalog or bypass semantic error handling when repairing a connection.
For Gemini/ChatGPT log review, stale tool definitions or end-to-end acceptance,
read [log-analysis.md](references/log-analysis.md). It distinguishes transport
success, backend execution and the result actually available to the agent.

## Deploy with the installed image's identity

- Preserve the requested image/tag, inspect architecture support, and record the
  resolved digest and runtime version. `latest` is mutable. The observed ARM64
  image was v0.9.5; this does not establish what the tag contains now.
- Inspect image `Config.User`, then the running user's numeric UID/GID, home and
  actual cache/database path. The observed image ran as `appuser` (UID 999), with
  cache at `/home/appuser/.crawl4ai`. A mount at `/root/.crawl4ai` did not persist
  the active cache. Do not solve this mismatch by switching the image to root.
- The observed v0.9.x image needed `CRAWL4AI_API_TOKEN` for access through
  published ports. Preserve an existing token; generate one for a new deployment
  in an ignored file with mode 0600. Use a stable `SECRET_KEY` for internal JWT
  signing across workers/restarts. Do not print resolved Compose environment.
- Use the requested shared memory and restart policy. This deployment used 1 GiB
  and `unless-stopped`. A tunnel-only host listener can be bound to
  `127.0.0.1:11235`; keep it private behind any HTTP adapter. A manually stopped
  container is not restarted by `unless-stopped` just because the host reboots.
- Grant the actual application UID write access to the mounted cache directory
  and its SQLite auxiliary files. Keep any host-user access deliberate. Numeric
  ownership on the host may display as an unrelated host account name.

## Validate content and persistence separately

1. Wait for `/health` after startup. A connection reset during startup can look
   like a missing-token bind failure; inspect readiness and logs before changing
   credentials. Confirm unauthenticated REST and MCP data access is rejected.
2. Make one authorized REST crawl and inspect `success`, individual result
   status and useful Markdown. Avoid asserting an old heading from a live page.
   For a persistence test explicitly enable caching: derive the serialized
   `CrawlerRunConfig(cache_mode=CacheMode.ENABLED).dump()` using the installed
   SDK, rather than guessing the enum serialization or relying on defaults.
3. Verify the cached URL and associated content in the mounted directory. A
   healthy service or successful scrape can still conceal failed cache writes.
   If the task calls for recreation/restart verification, compare the stored
   record and read cached content from the replacement container without
   another network fetch. Preserve existing data.
4. GET `/mcp/sse` with authorization when that transport is present. Verify
   `text/event-stream`, then initialize, send `notifications/initialized`, list
   tools and call a useful tool such as `md`. A HEAD response alone does not
   qualify SSE. Its message POSTs may return 202 with plain text `Accepted`,
   rather than a JSON body; JSON-RPC results arrive on the SSE stream.

## SQLite permissions: avoid a diagnostic-induced failure

A host SQLite connection with `mode=ro` can still create `-wal` / `-shm` files
with the host caller's UID. A later application write can fail with
`attempt to write a readonly database` even when the main `.db` is owned by the
application and the crawl itself succeeds.

Prefer database inspection through `docker exec` as the same UID as the actual
application worker. Check worker identity when an exec override or privilege
transition exists. For diagnosis inspect directory, `.db`, `-wal`, and `-shm`
ownership, permissions and mount writability; fixing only the directory may not
fix existing auxiliary files. Correct only the affected cache paths. Do not
delete SQLite auxiliary files as a permissions repair. If connections retain the
old access mode, drain in-flight requests and restart only the affected service
and its tunnel child as needed, then prove a new cached record can be written.

## Connect to ChatGPT when requested

Use [secure-mcp-tunnel](../secure-mcp-tunnel/SKILL.md) for profiles, supervision,
authentication and verification boundaries. Keep local preparation independent
of a missing tunnel ID; honor an explicit user checkpoint before connecting.

The observed tunnel-client 0.0.18 accepted Streamable HTTP or stdio targets,
while Crawl4AI exposed legacy SSE. Inspect current transports before choosing an
adapter for a new installation. On this host the historical bridge filename
now contains the stdio-to-HTTP relay for the common facade; do not replace it
with the former raw SSE relay.
The inspected v0.9.5 `ask` searches bundled documentation/code with BM25 and
does not call a model. Features that actually use an LLM need their own provider
configuration; do not provision model credentials merely to connect MCP.
