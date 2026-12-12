# Common MCP service and direct HTTP

Caddy proxies authorized requests to the loopback Streamable HTTP service.
The existing ChatGPT tunnel uses the stdio relay to reach the same service.
Keep one bounded catalog and one content store for both paths. For release
and state locations see [this-host.md](this-host.md).

## Transport and policy

- The packaged `crawl4ai-mcp` command runs the SDK in process. Keep its
  dedicated process, URL validation, pinning proxy, verified TLS and PDF
  checks. Native mode rejects user JavaScript, hooks and unsafe configuration.
  `execute_js` is hidden by default and refused on direct calls.
- The HTTP facade returns JSON to MCP POSTs. HEAD on the MCP route can
  return 200 while GET returns 405. Neither proves a tool ran. The stdio
  relay uses four workers and locked output to preserve concurrent requests
  and JSON-RPC IDs. `CRAWL4AI_HTTP_BRIDGE_URL` selects its loopback target.
- The default backend limits are four concurrent operations, a 30-second
  queue wait and a 120-second call deadline. Check `reason` and retry hints
  for transient failures. Avoid automatically replaying tool calls.
- Only SSE mode opens an authenticated loopback session per upstream
  operation. It uses `CRAWL4AI_UPSTREAM_SSE_URL` and the private
  `CRAWL4AI_AUTH_FILE`. The packaged native command ignores these settings.
  Native resource and template lists are empty. SSE can forward resource
  operations to the old backend.

## Tool checks

Use the fork's `integrations/mcp/README.md` for examples. Compare current
`tools/list` results across HTTP and stdio before diagnosing cached client
definitions. Expect nine read-only, non-destructive tools by default. Internal
cache, document and artifact writes are expected. Only `read_document` and
`ask` advertise `openWorldHint=false`. Client approval remains a client decision.

- `md`, `html` and `ask` return stored views. The default chunk is 10,000
  Unicode characters and the maximum is 20,000. Follow `next_offset` with
  `read_document` using the same `document_id`. Reassemble stored JSON before
  parsing. Outline mode exposes H1–H3 and section IDs. Snapshots have
  `expires_at=null`. A missing ID yields `document_not_found`. Reissue the
  original request if recovery is necessary.
- `md` accepts `filter_type`, `query`, `cache_mode` and legacy `cache_revision`.
  Legacy `f/q/c` aliases work unless they conflict. `md`, `html`,
  `extract_by_selector` and `extract_json` default to `cache_mode="bypass"`
  (live fetch, no page-cache read or write); pass `enabled`, `read_only` or
  `write_only` to use the page cache and check `cache_mode`, `cache_status`
  (`hit` or `fetched`) and `cached_at`. `crawl` also defaults to
  `crawler_config.cache_mode="bypass"`. `pdf` and `screenshot` always fetch
  the live page. Legacy `cache_revision` cannot be combined with `cache_mode`.
  With default `cache_revision="0"`, raw, fit and BM25 use the crawl result
  for HTTP status (cache hits report `status_code=null`,
  `http_status_verified=false`). Native mode rejects `llm`. `ask` searches
  bundled documentation and code locally.
- BM25 uses raw Markdown paragraphs with `score_ratio`, `max_results` and
  `context_paragraphs`. Tracking cleanup is opt-in and precedes filtering
  and pagination. Check `original_document_id` and `cleanup` when enabled.
- `extract_by_selector` supports CSS, paired `attributes` and Markdown blocks.
  For Markdown output omit attribute options and `include_html=true`.
  `extract_json` uses `x-selector` and `x-attribute` inside JSON Schema.
  Put the repeated selector on the array and fields inside `items`.
  External and dynamic references are refused.
- `md` and both extractors support CSS `wait_for_selector`, `wait_timeout_ms`
  (1–30,000, default 10,000, requires a selector) and `delay_seconds` (0–10).
  An active wait defaults to `write_only` caching (or `bypass` if explicitly
  requested), rejects `enabled`/`read_only`, and reports `cache_read=false`.
  Delayed inline HTML also requires a selector. Distinguish `wait_timeout`
  from a successful empty match.
- Check `isError`, `error.code`, `reason` and `parameter_path` where available.
  For `crawl`, inspect `partial_failure` and every row. A mixed batch can
  contain useful successes alongside failures.
- `pdf` and `screenshot` return metadata and a signed URL. Base64 requires
  explicit opt-in. Check size and SHA-256, PDF page count or PNG dimensions,
  and rejection of missing or invalid tokens. A download URL alone grants
  access to its object. Keep it private.

## Proxy and acceptance

Keep the existing Caddy access rules. Do not expose the backend or private
directories. The tracked examples under `integrations/mcp/deploy/` refer to
the historical layout. Verify the deployed imports and static paths. Preserve
artifact access-log suppression and the global query filter from
`caddy-log-redaction.caddy` for original URIs in error logs. Preserve the
artifact route order so the token moves to the redacted Authorization header
before removal from the upstream query.

Use the fork's `deploy/native-mcp/README.md` for the isolated test and live
`integrations/mcp/verify.py` flags. Check direct Caddy access and the local
relay, then obtain fresh connected-client evidence independently. Refresh
client tool definitions after schema changes. See [log-analysis.md](log-analysis.md)
for attribution and reporting. Documentation updates alone do not require a
service restart.
