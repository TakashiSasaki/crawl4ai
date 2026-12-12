---
name: crawl4ai-service
description: Maintain or diagnose the self-hosted Crawl4AI MCP service, its packaged native SDK backend, persistent stores, Caddy and ChatGPT tunnel, including acceptance and SSE rollback. Excludes ordinary page retrieval.
---

# Crawl4AI service

Read [this-host.md](references/this-host.md) before changing the deployment.
Use [direct-http.md](references/direct-http.md) for the shared tool contract
and proxy, and [log-analysis.md](references/log-analysis.md) to distinguish
transport, execution and connected-client delivery.

## Identify the running build

- Use the `codex/local-enhancements` branch of `TakashiSasaki/crawl4ai`,
  pinned to upstream `v0.9.6`. The old bridge history lives in the
  `integrations/mcp` subtree. Maintain the facade in `crawl4ai/agent_mcp`.
- Check the effective user unit, startup log, loopback `/healthz` and MCP
  initialize response. Match the running version to the staged release's
  `source-revision.txt`. Report a newer documentation HEAD separately.
- The wheel command `crawl4ai-mcp` defaults to `native`. It owns the SDK and
  outbound policy in one dedicated process. Keep TLS, browser and PDF
  destination checks intact. No upstream container or Bearer file is needed.
  `crawl4ai-mcp --backend sse` and the default `integrations/mcp/server.py`
  launcher use the authenticated legacy backend for rollback.
- Confirm `upstream_transport`. Native health reports the local build in both
  upstream version fields. SSE health probes the old backend separately.
  Check tool results even if the HTTP status and version look correct.

## Protect state and ingress

Keep releases, browser binaries, private configuration, verification data
and both writable stores outside the checkout. Preserve the whole SDK
`.crawl4ai/` tree and separately preserve `content.sqlite3`, `artifacts/` and
the original private `.download-key` together. A regenerated key invalidates
existing signed downloads. Never publish URLs containing tokens. Use the
worker UID for SQLite inspection and consistent private copies for testing.

Preserve the existing Caddy policy and token redaction. Direct HTTP and
the existing ChatGPT tunnel's stdio relay must reach the same bounded
service. Leave the tunnel running during HTTP updates. Never launch a second
poller. If the relay itself changes, wait for dispatcher `active=0` before
restarting its owning unit.

## Release and recovery

Use the fork's `deploy/native-mcp/README.md` for the exact procedure. Stage
a reviewed commit on the root filesystem with `service.py`. Check a disposable
copy of each store with the staged wheel before activation. Verify fresh
retrieval, cache writes, saved IDs and previously issued signed URLs across
restart. Test both ingress paths and record connected-client evidence
separately. Never reuse earlier bridge results as native acceptance.

On failure inspect the activation backups, restore the previous override or
its prior absence and verify the recovered backend. Preserve newer writes.
Restore complete store snapshots only when data recovery is needed. When
returning to SSE, check container readiness and authentication first. Keep
the same bounded facade, signing key, Caddy site and tunnel.
