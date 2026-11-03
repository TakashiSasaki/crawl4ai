# Crawl4AI HTTP adapter

Read `/data/AGENTS.md` and `/data/crawl4ai-mcp/AGENTS.md` before workspace changes.

The adapter speaks Streamable HTTP externally and authenticated MCP/SSE to the
existing backend. Preserve upstream tool schemas, content, structured results,
and errors; do not implement a second REST tool catalog.

ChatGPT continues to use `tunnel-client@crawl4ai.service`. Do not change its
profile or restart the backend to deploy this adapter. Bind this service to
loopback and publish only the intended routes through Caddy.

Validate with `.venv/bin/python -m unittest discover -s tests -v` and
`.venv/bin/python -m pip check`. Never commit runtime credentials or verification
payloads. Keep the installed and bundled `crawl4ai-service` skill synchronized.
