# Crawl4AI HTTP adapter

Read `/data/AGENTS.md` and `/data/crawl4ai-mcp/AGENTS.md` before workspace changes.

The adapter speaks Streamable HTTP externally and authenticated MCP/SSE to the
existing backend. The agent facade intentionally adds bounded document output,
artifacts, descriptive schemas and extraction tools. Preserve old argument
aliases internally and forward unrelated MCP operations without alteration.

ChatGPT continues to use `tunnel-client@crawl4ai.service`. Its existing bridge
path now relays to the common local HTTP service; retain the profile/ID and wait
for dispatcher active=0 before restarting that owning service. Do not restart
the backend to deploy this adapter. Bind to loopback. Artifact URLs require
their per-object token; never log those tokens or expose the storage directory.

Validate with `.venv/bin/python -m unittest discover -s tests -v` and
`.venv/bin/python -m pip check`. Never commit runtime credentials or verification
payloads. Keep the installed and bundled `crawl4ai-service` skill synchronized.
