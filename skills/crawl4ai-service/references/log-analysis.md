# Agent use, log diagnosis and acceptance

Use this when the operator asks whether Gemini/ChatGPT calls worked, why a tool
was refused, or whether facade output is usable by an agent. Paths, transport
owners and data protection are in [direct-http.md](direct-http.md).

## Bound and correlate the review

Fix a UTC review window and state it in the result. Caddy's JSON access log is
`/home/ubuntu/caddy/logs/crawl4ai-access.log`; correlate it with
`journalctl --user -u crawl4ai-mcp-http.service` and timestamped
`docker logs crawl4ai` for that same window. Read records with a parser and
summarize relevant groups instead of dumping scanners, request headers or large
bodies into the conversation. Save detailed reports only in private ignored
`/data/crawl4ai-mcp/main/verification/`.

The operator may keep using Gemini during the investigation. Record a later
supplementary window explicitly; do not combine an old request count with newer
tool outcomes or attribute your own diagnostic requests to the operator. Native
SSE/stdio checks and test clients on the host are not external Gemini traffic.

Identify the likely client from both IP policy and User-Agent, not the UA alone.
The observed Gemini calls used Google IP ranges and UA `Google`; the operator's
report provides the client attribution. A source blocked on `/mcp` but receiving
200 on `/` matches Caddy's per-route policy, rather than an all-port ban. If
diagnosis does reach Fail2Ban, retain its all-port policy and existing ISP
exemptions. Log review is not a reason to enable a disabled tool or relax ingress.

## Interpret each layer separately

- Caddy HTTP 200/202 establishes transport handling. Notifications normally get
  202 with no body; protocol messages are not a count of page fetches.
- Facade `tool_call` records carry operation_id, tool, status, error_code,
  elapsed_ms and response_chars. Native backend HTTP status and FETCH/SCRAPE/
  COMPLETE records establish the operation it performed. `ask` searches bundled
  docs/code and does not prove that a browser fetched a website.
- Original v0.9.5 MCP encodes some HTTP failures inside ordinary text while
  isError remains false. The facade normalizes that. A backend 403/422 with
  public HTTP 200 is still a tool failure; check facade status and MCP isError.
  Do not retain a false success merely because the outer response was 200.
- Native fetch completion does not prove that the client received useful text.
  For large results compare returned_chars, total_chars, has_more and next_offset.
  Reconstruct saved chunks to qualify completeness. Caddy size is bytes;
  response_chars counts the serialized MCP result, including its wrappers;
  returned_chars counts document characters. None is a token count.
- Initial HEAD/GET/OAuth probes may receive 405/406/404 and still be followed by
  useful POSTs. Match errors to the relevant method and time instead of calling
  all 4xx fatal. The present facade uses HEAD 200 and GET 405. Former empty GET
  SSE streams produced client-side broken-pipe closures; subsequent POST success
  is separate evidence. A requested stream timeout is a clue, not proof of cause.

When execute_js is refused, check its actual backend feature flag and facade
disabled-tool configuration. A cached client definition can still list it after
the current tools/list has hidden it. Report that discrepancy; preserve the
disabled state unless changing it is part of the user's task.

## Qualify the client-visible result

Reuse the repository's verify.py and fixture tests for the changes under test;
do not copy their implementation into the skill. Fixture coverage establishes
Unicode chunk reconstruction, section boundaries, artifact bytes/auth/persistence,
extraction correctness, parallel stdio calls, and token-safe proxy error logs.
Live verification should use a few bounded calls. Page content changes: choose
selectors present in the current page, rather than assuming example.com still
has its former H1. Keep deterministic DOM assertions in fixtures.

If the connected Crawl4ai plugin is available, discover its tools and concrete
argument schemas. A post-deployment cache may still expose the former seven
tools and f/q/c fields even while the server lists nine tools. Use a supported
legacy alias for a compatibility check and request a client tool-list refresh
for new operations. Do not pass removed output_path just because it remains in
cached metadata. Do not enable execute_js to satisfy a stale definition.

For a connected md call, save only isError, document_id, total_chars,
returned_chars and has_more. For pdf, save only artifact presence, size, pages
and whether Base64 was absent. Never print the signed download URL or its token.
Correlate the call with tunnel initialization/version and dispatch/delivery
state before attributing success to that tunnel. A ready poller alone, an idle
not_observed MCP state, or an empty tools_list health field does not establish
tool failure. Attribute a user screenshot separately when no call is available.

The 2026-11-04 acceptance demonstrated both useful connected-plugin results and
healthy tunnel dispatch without failures/timeouts. Later reviews need current
evidence; dated snapshot sizes and counters are not freshness or content tests.
