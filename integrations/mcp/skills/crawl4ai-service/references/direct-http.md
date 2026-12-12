# Common agent facade and direct HTTP on this host

ChatGPT keeps its existing Secure MCP Tunnel. Other agents use direct HTTP.
Both now use one agent facade: do not revert one path to the native unbounded
MCP catalog while repairing a connection.

## Owners and retained data

- Public MCP: `https://crawl4ai.moukaeritai.work/mcp` (Streamable HTTP, JSON).
- Source: `/data/crawl4ai-mcp/main`, shared bare storage `.bare` in its parent.
  Private GitHub: `https://github.com/TakashiSasaki/crawl4ai-mcp`; remote `github`,
  fetch scope `main` only. Follow `/data/AGENTS.md` for worktrees.
- User service `crawl4ai-mcp-http.service` binds `127.0.0.1:8784`.
  Python is `.venv/bin/python` in that source worktree.
- Existing tunnel's stdio command still uses
  `/home/ubuntu/crawl4ai-service/sse_stdio_bridge.py`. Its contents are installed
  from the tracked `stdio_http_bridge.py`, now relaying to the local HTTP facade.
  Preserve the profile, ID, runtime credential reference and one owning poller.
  The relay uses four worker threads and locked stdout writes. Preserve concurrent
  request handling and JSON-RPC IDs; a blocking stdin-to-HTTP loop serializes
  parallel agent calls and can create client timeouts.
- Native upstream: authenticated `127.0.0.1:11235/mcp/sse`, Crawl4AI v0.9.6 in the current pinned deployment. The facade reads the full Bearer value from
  `/home/ubuntu/crawl4ai-service/.mcp-authorization` (0600). Keep it private.
- Upstream cache: `/home/ubuntu/.crawl4ai_cache`, owned by the actual container
  worker UID. Do not open its SQLite from the host's different UID.
- Facade snapshots/artifacts: `/home/ubuntu/.local/share/crawl4ai-mcp`, owned by
  ubuntu. Preserve `content.sqlite3`, `artifacts/` and `.download-key` together.
  No automatic expiry/eviction. Stored/last-seen timestamps describe snapshot
  capture, not proof of a new origin fetch.
- Build identity: `0.9.6+local.<short-sha>[.dirty]` from `upstream-version.txt`
  and Git. Compare startup and MCP initialize with the adapter version in
  `/healthz`. The same response shows the backend version observed at `/health`
  and whether it agrees with the expected version.

The installed skill and `skills/crawl4ai-service/` in this repository must match.
Never stage the entire unrelated `~/.codex` checkout to publish skill changes.

## Agent-facing behavior

Read the owning README for complete schemas/examples. Relevant invariants:

- `md` defaults to 10,000 Unicode characters; `chunk_size` is capped at 20,000.
  `read_document(document_id, offset, chunk_size)` reads the same stored text
  without another backend call. Reconstruct all chunks before parsing stored
  JSON. `mode=outline` exposes H1-H3/section IDs; `section_id` reads that section.
  Saved document responses have `expires_at=null`; there is no automatic TTL or
  eviction. Missing IDs return `document_not_found` and ask the client to repeat
  its original request. An ID alone cannot recover a deleted record's URL.
- Public names are `filter_type`, `query`, `cache_revision`; old `f/q/c` still
  work internally. `cache_revision` is the upstream revision string, not a
  boolean cache-bypass switch. Conflicting aliases fail explicitly.
- BM25 uses raw Markdown, paragraph matches and configurable neighbor context.
  `score_ratio`, `max_results`, `context_paragraphs` tune it; snapshot pagination
  follows filtering. Japanese uses character bigrams as well as Latin tokens.
- `md(strip_tracking_urls=true)` cleans recognized tracking parameters and ad
  redirects before BM25 and pagination. It preserves readable labels, product
  identifiers, meaningful query parameters and known signed URLs; unknown long
  URLs are retained. Cleanup is opt-in and can reformat Markdown. Original text
  is saved under original_document_id; cleanup reports input/output chars and
  changed/unlinked URL counts. Never overwrite old snapshots or expire them.
  The initial saved Amazon sample shrank from 57913 to 16435 characters; this
  is a dated local measurement, not a bot-block-bypass guarantee.
  extract_by_selector(output_format="markdown") keeps headings, links and
  tables per matched block; it accepts the same optional tracking cleanup.
  Reject combinations with attribute/attributes/include_html=true. Preserve
  legacy text and attribute modes. verify.py --check-stdio --research qualifies
  these paths through the actual backend; unit tests cover code, reference links,
  tables, signed URLs and original snapshot recovery.
- `pdf`/`screenshot` return artifact metadata and a protected download URL.
  Raw data appears only with `include_base64=true`. PDF has page_count.
- Artifact URLs are bearer capabilities with stable HMAC tokens. They work
  outside the MCP IP list but require the per-object token. Caddy must redact
  tokens from both access and error logs. Do not copy tokens into evidence.
- `extract_by_selector` uses CSS; `extract_json` uses JSON Schema with
  `x-selector` and `x-attribute` annotations. A plain JSON Schema cannot infer
  selectors. Extraction fetches through the existing backend `crawl`, not a
  new unrestricted HTTP client; external/dynamic schema references are rejected.
  `attributes=["text","href"]` returns dictionaries in one fetch; missing
  attributes are null and href/src resolve against the final URL and HTML base.
  Do not combine it with `attribute` or `include_html=true`. Legacy attribute
  values remain unchanged. In JSON extraction, put the repeated-row selector
  on the array and field selectors inside items; missing optional fields are
  omitted. The tool description contains a tested table example.
- `md` and both extractors accept `wait_for_selector`, `wait_timeout_ms`
  (1..30000, default 10000, requires a selector) and `delay_seconds` (0..10).
  Only CSS waits are accepted; the backend always receives an explicit css:
  prefix. Active waiting forces WRITE_ONLY cache mode and records cache_read=false,
  preserving snapshots without expiry. md ignores cache_revision for this fresh
  path; raw/fit generation matches v0.9.5, with BM25 applied afterward. llm with
  waiting is rejected before fetching. Zero delay alone retains the native path.
  raw: HTML also needs a selector with delay, since v0.9.5 otherwise skips browser
  rendering and ignores delay. Never silently ignore an unsupported wait.
  CSS deadline failures are `wait_timeout`, distinct from a successful empty
  extraction and from navigation errors.
- Invalid arguments expose bounded key names, allowed/missing keys, constraint
  and parameter_path without copying input values. Do not forward jsonschema's
  raw exception message; it can contain the caller's values. Nested anyOf errors
  should identify the useful failing branch.
- `execute_js` is hidden and direct calls fail while the backend flag is off.
  Keep `CRAWL4AI_DISABLED_TOOLS` aligned with actual backend configuration.
  Deprecated output_path and hooks.code are removed from public schemas.
- The nine retrieval tools explicitly publish `readOnlyHint=true` and
  `destructiveHint=false`, with descriptions disclosing internal cache,
  snapshot/artifact writes. `ask` and `read_document` have `openWorldHint=false`;
  page retrieval tools have `openWorldHint=true`. An enabled `execute_js` is
  explicitly not read-only; unknown upstream tool annotations remain intact.
  This deployment rejects caller-supplied crawl JavaScript and disables backend
  hooks. Reassess the crawl classification before enabling actions or hooks.
  Check the actual HTTP and stdio catalogs, then refresh client tool definitions;
  annotations do not override a client's approval settings.
- Upstream may put HTTP errors in ordinary text with isError=false. The facade
  normalizes these and success:false into actual MCP errors. Never count HTTP
  200 alone as successful tool execution. `ask` is bundled docs/code retrieval,
  not an LLM call. Do not provision model credentials to make it work.
- Each upstream operation has its own SSE session, bounded timeout/concurrency,
  and no automatic tool-call replay. Unrelated resources and rich results retain
  their native MCP representation. Drop only the inbound id/jsonrpc envelope
  before the SDK assigns its own upstream ID; preserve request/result metadata.

## Public proxy and logging

Caddy's root config imports the tracked site's `deploy/Caddyfile` and imports
`deploy/caddy-log-redaction.caddy` inside its global options. Access-log skipping
alone does not protect URL tokens: Caddy retains original URIs in error events.
The global query filter masks `token` there. The artifact route uses an explicit
`route` so Authorization is set before removing token from the upstream URI.
Its standard Authorization header is redacted by Caddy. Retain both protections.

MCP still allows Google official IPs plus Google* UA, and existing trusted
host/loopback/research networks. Root is public; artifact downloads require their
token. REST/admin/native SSE are not exposed. Preserve Fail2Ban all-port bans
and existing ISP exemptions. No empty GET SSE subscription is opened: GET is
405 and HEAD is a lightweight 200 (within the existing MCP network policy).

Operation logs record only operation ID, tool, outcome, error code, classified
reason, elapsed time and response size. Do not add arguments, content, authorization or download URLs.
Client disconnection from the former empty SSE subscriptions produced Caddy
broken-pipe noise; do not mistake that for backend tool execution failure.

## Qualify and deploy

```sh
cd /data/crawl4ai-mcp/main
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m pip check
.venv/bin/python verify.py --url https://crawl4ai.moukaeritai.work/mcp --check-stdio --artifacts --extraction
.venv/bin/python verify.py --url https://crawl4ai.moukaeritai.work/mcp --check-stdio --followup
```

Fixture tests include 180k+ Japanese/emoji reconstruction, saved section reads,
artifact bytes/auth/persistence, schema/extraction correctness, metadata/error
parity, and a separate Caddy instance testing token redaction during a proxy
failure. Live verify performs a few real crawls and PDF generation; it prints
metadata only. Keep raw evidence under ignored private `verification/`.
The followup option uses self-contained delayed raw HTML with a CSS wait to
exercise the actual browser without publishing fixtures or weakening egress.
It verifies paired fields, both extractors, raw/fit/BM25, explicit delay, timeout
classification, argument repair and missing-document recovery.

Prepare/validate Caddy imports and the HTTP service first. Install the tracked
stdio bridge to the existing path only after the facade passes acceptance. Check
dispatcher active=0 before restarting only `tunnel-client@crawl4ai.service`.
Do not start a second poller. Verify polling/ready and actual local bridge calls.
Refresh tools in ChatGPT/Gemini after schema changes. Local bridge and HTTPS
checks are not independent evidence of a new ChatGPT UI call.
When a connected Crawl4ai plugin is available, discover its actual tool schema
and use a bounded call to qualify that path as described in
[log-analysis.md](log-analysis.md). Tool metadata can remain cached after the
server has changed; refresh the client before concluding that discovery failed.

Skill/documentation-only updates do not require redeploying the service. Record
the last loaded application revision separately from a newer documentation HEAD;
do not claim that a docs-only SHA is the running build or restart supervisors
solely to update that label. Recheck the build identity when code is deployed.

Rollback restores the previous stdio bridge/HTTP code under the same supervisors,
while retaining data and signing keys. Preserve token redaction whenever artifact
URLs remain usable. Do not delete cache or start a replacement tunnel to recover.
