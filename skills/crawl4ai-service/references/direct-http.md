# Direct Streamable HTTP MCP on this host

The operator requested two concurrent paths: ChatGPT through its existing
Secure MCP Tunnel, and other agents through direct HTTP. Do not replace or
disable the ChatGPT tunnel when maintaining this endpoint.

## Runtime and ownership

- Public MCP: `https://crawl4ai.moukaeritai.work/mcp` (Streamable HTTP, stateless,
  JSON responses). The root page reports its endpoint and transport.
- Source: `/data/crawl4ai-mcp/main`; shared bare Git storage:
  `/data/crawl4ai-mcp/.bare`. GitHub remote is `github`, fetch scope `main` only.
  Private repository: `https://github.com/TakashiSasaki/crawl4ai-mcp`.
- Python: `/data/crawl4ai-mcp/main/.venv/bin/python`.
- Supervisor: systemd user `crawl4ai-mcp-http.service`, enabled, bound to
  `127.0.0.1:8784`. Tracked unit: `deploy/crawl4ai-mcp-http.service`.
- Caddy: `/home/ubuntu/caddy/Caddyfile` imports
  `/data/crawl4ai-mcp/main/deploy/Caddyfile`; reload the existing `caddy.service`
  after validation. Do not replace other site blocks.
- Upstream: existing `http://127.0.0.1:11235/mcp/sse`, Crawl4AI v0.9.5 at setup.
  Keep this Docker port on loopback; the adapter does not publish REST/admin.
- Authorization: existing private
  `/home/ubuntu/crawl4ai-service/.mcp-authorization` (full Bearer value, mode
  0600). The adapter reads it on each operation; no token is sent to HTTP clients.
- Cache: the backend's existing `/home/ubuntu/.crawl4ai_cache`. The adapter adds
  no second cache and does not delete or maintain this DB.
- Build identity: `0.9.5+local.<short-sha>[.dirty]`, based on
  `upstream-version.txt`. Compare `/healthz`, MCP `serverInfo.version` and the
  startup log after deploying a committed revision.

The bundled skill under `skills/crawl4ai-service/` is versioned with this
adapter. Keep it synchronized with the installed skill. Never stage the whole
`~/.codex` checkout to publish a skill update.

## Protocol and access boundaries

The adapter forwards MCP tools, resource lists/templates and reads to the
authenticated SSE service rather than regenerating the REST tool catalog.
Preserve input schemas, annotations, cursors, `_meta`, rich content,
structuredContent, tool errors and JSON-RPC error codes. In SDK 1.30.0 low-level
inbound models retain `id` and `jsonrpc` as extra fields: remove only that wire
envelope before `ClientSession.send_request` creates its upstream envelope.

Each operation uses its own initialized SSE session. This isolates concurrent
callers and makes the next operation reconnect after a failure. Do not add
automatic retries of tool calls: tools such as `execute_js` need not be
idempotent. Default limits are four concurrent operations, five seconds waiting
for a slot, ten seconds to connect and 120 seconds total per operation.

Caddy applies the same IP policy as the existing SearXNG and X-Scraper endpoints:
Google official network ranges require a `Google*` User-Agent; the host,
loopback and `133.71.0.0/16` are trusted without that UA. Other MCP/health clients
are disconnected. "No authentication" is the client configuration only within
this network policy. An arbitrary client outside it is not yet authorized.
Inspect the tracked Caddy snippet when adding a specific new client.

The root page is public, OAuth discovery returns 404, and all other routes are
404. The adapter validates MCP Host/Origin. Preserve the operator's existing
Fail2Ban all-port blocking policy and ISP exemptions; an HTTP deployment is not
authorization to change them.

## Verify the actual boundary

```sh
cd /data/crawl4ai-mcp/main
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m pip check
curl --fail http://127.0.0.1:8784/healthz
.venv/bin/python verify.py --url https://crawl4ai.moukaeritai.work/mcp --check-stdio
systemctl --user status crawl4ai-mcp-http.service tunnel-client@crawl4ai.service --no-pager
```

`verify.py` does an actual crawl of `https://example.com/` by default. It compares
the HTTP and existing stdio catalogs against the native SSE catalog, then calls
`md` concurrently through HTTP and stdio. The fixture suite covers rich results,
MCP errors, pagination, auth failures/rotation, timeouts, concurrency limits,
recovery and Host/Origin restrictions. Credentials and result bodies stay out of
tracked evidence. Local `verification/` is ignored.

`/healthz` proves adapter liveness, not upstream tool success. Native SSE success
and the stdio bridge check are not new ChatGPT acceptance evidence. Inspect
existing tunnel health (`/health?details=true` through its health URL file) for
polling, dispatch and delivery. Attribute a later real ChatGPT result separately.

After Caddy publication, verify a certificate-validated HTTPS tool call and
check that a non-trusted source cannot call `/mcp` even with forged Google UA or
forwarded IP headers. Loopback `127.0.0.2` is outside this snippet's trusted IPs
and can be used as a bounded local denial test while the public root remains
reachable. Do not count HTTP 200 on the root or a HEAD probe as MCP acceptance.

## Deploy or roll back only HTTP

Install pinned `requirements.lock`, install the tracked user unit, reload the
user manager and restart only `crawl4ai-mcp-http.service`. Validate Caddy before
reloading. Preserve the existing tunnel PID/profile and Docker/cache mounts.

For rollback remove only this site's import from Caddy, validate/reload, then
disable/stop only `crawl4ai-mcp-http.service`. Keep source, the existing container,
cache, tunnel and private credentials available. A TLS handshake immediately
after first publication can precede certificate issuance; inspect Caddy's
ACME progress rather than repeatedly restarting services.
