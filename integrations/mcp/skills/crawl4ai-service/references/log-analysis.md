# Diagnose agent calls and qualify results

Use [this-host.md](this-host.md) to identify the running release and
[direct-http.md](direct-http.md) to interpret the shared tool contract.

## Correlate a bounded window

Record a UTC window, build version and `upstream_transport`. Review the
Caddy access log for direct requests, the user journal for
`crawl4ai-mcp-http.service` and the existing tunnel's dispatch and delivery
records for connected calls. Native requests run inside the HTTP worker.
Consult container logs only when investigating the legacy SSE path.
A missing Caddy event is expected for the local stdio relay.

Parse and summarize relevant records privately. Keep source addresses,
policy values, headers, arguments, bodies, signed URLs, credentials and raw
logs out of reports. Separate operator traffic from diagnostic calls and
record later windows separately. A user agent alone cannot identify a client.
Do not weaken ingress or enable disabled tools to diagnose a refusal.

## Interpret each layer

1. HTTP success shows transport handling. An initialized notification can
   receive 202 without a body. HEAD and GET probes have different semantics
   from a tool POST. Match failures to the method and time.
2. Correlate `tool_call` fields `operation_id`, `tool`, `status`, `error_code`,
   `reason`, `elapsed_ms` and `response_chars` with the MCP result. Inspect
   `isError`, per-URL status and `partial_failure`. Distinguish target refusal,
   browser failure, queue timeout and backend failure. Check
   `http_status_verified` before claiming a target status.
3. A saved document, SDK cache hit or bundled `ask` response does not establish
   a fresh browser fetch. Use a unique controlled page with independent hit
   evidence for that claim. Check persistence separately using a known cache
   record and its body files.
4. Compare `returned_chars`, `total_chars`, `has_more` and `next_offset`.
   Reconstruct the saved text to check completeness. Caddy counts bytes,
   `response_chars` measures the serialized result and `returned_chars` counts
   document characters. None measures tokens.

## Confirm delivery

Compare the client's actual tool definitions with the current nine-tool
catalog. An old schema can still list `execute_js`, removed parameters or
legacy aliases. Refresh discovery before diagnosing a server regression.

For a connected call, use a small `md` chunk and check a continuation.
Record success, lengths and pagination without page content. For a PDF,
report size, page count, digest comparison and absence of inline Base64.
Correlate current initialization, dispatch and response delivery with that
call. A healthy poller, a local relay test or an earlier screenshot cannot
establish a new ChatGPT call. Label direct HTTP, local stdio, connected
plugin and user-interface evidence separately, including any gaps.
