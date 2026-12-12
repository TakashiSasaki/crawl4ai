# Crawl4AI HTTP adapter

On this host, follow `/data/AGENTS.md` and the fork workspace instructions in
`/data/crawl4ai/AGENTS.md`.

The fork serves Streamable HTTP through its packaged native SDK backend.
The historical adapter retains an authenticated MCP/SSE rollback path.
The agent facade intentionally adds bounded document output,
artifacts, descriptive schemas and extraction tools. Preserve old argument
aliases internally and forward unrelated MCP operations without alteration.

ChatGPT continues to use `tunnel-client@crawl4ai.service`. Its existing bridge
path now relays to the common local HTTP service; retain the profile/ID and wait
for dispatcher active=0 before restarting that owning service. Do not restart
the tunnel to deploy the HTTP service. Bind to loopback. Artifact URLs require
their per-object token; never log those tokens or expose the storage directory.

Validate with `.venv/bin/python -m unittest discover -s tests -v` and
`.venv/bin/python -m pip check`. Never commit runtime credentials or verification
payloads. Keep the installed and bundled `crawl4ai-service` skill synchronized.
