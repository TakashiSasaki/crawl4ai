#!/bin/bash
# Exercise a staged release with the development partition detached locally.
set -euo pipefail
if [[ ${1:-} != --isolated ]]; then
    if [[ $# != 1 ]]; then
        echo "Usage: $0 /home/ubuntu/.local/share/mcp-deploy/releases/RELEASE" >&2
        exit 2
    fi
    release=$(realpath "$1")
    test -f "$release/ready.json"
    test "$(findmnt -n -o TARGET -T "$release")" = /
    cd "$HOME"
    exec sudo unshare --mount --propagation private bash -ec '
        umount -l /data
        ! mountpoint -q /data
        exec runuser -u "$1" -- "$2/crawl4ai/deploy/rootfs/check.sh" --isolated "$2"
    ' _ "$(id -un)" "$release"
fi
if mountpoint -q /data || [[ -e /data/crawl4ai-mcp/main/server.py ]]; then
    echo '/data must be detached in the private namespace' >&2
    exit 1
fi
release=$2
for port in 18781 18784; do
    if [[ -n $(ss -ltnH "sport = :$port") ]]; then
        echo "Verification port is already in use: $port" >&2
        exit 1
    fi
done
crawl="$release/crawl4ai"
searx="$release/searxng"
caddy=$(jq -er .caddy "$release/ready.json")
"$HOME/.local/bin/caddy" validate --config "$caddy" --adapter caddyfile > "$release/check-caddy.log" 2>&1
CRAWL4AI_HTTP_PORT=18784 CRAWL4AI_CONTENT_DIR="$release/check-content" \
    "$crawl/.venv/bin/python" "$crawl/server.py" > "$release/check-crawl.log" 2>&1 &
crawl_pid=$!
trap 'kill "$crawl_pid" ${searx_pid:+"$searx_pid"} 2>/dev/null || true' EXIT
"$searx/run.sh" --transport streamable-http --host 127.0.0.1 --port 18781 > "$release/check-searx.log" 2>&1 &
searx_pid=$!
for ((i=0; i<30; i++)); do
    if curl -fsS http://127.0.0.1:18784/healthz >/dev/null 2>&1 &&
        curl -fsS http://127.0.0.1:18781/healthz >/dev/null 2>&1; then break; fi
    sleep .3
done
"$crawl/.venv/bin/python" "$crawl/verify.py" --url http://127.0.0.1:18784/mcp \
    --check-stdio --stdio-script "$crawl/stdio_http_bridge.py" --stdio-url http://127.0.0.1:18784/mcp \
    > "$release/check-crawl-mcp.log" 2>&1
"$searx/.venv/bin/python" "$searx/test_client.py" --transport http --mcp-url http://127.0.0.1:18781/mcp \
    --query searxng --engines github --language all --require-results --probe > "$release/check-searx-mcp.log" 2>&1
image=$(docker compose -p searxng-mcp-local -f "$searx/compose.rootfs.yaml" config --images)
docker run --rm --network none --entrypoint /usr/local/searxng/.venv/bin/python \
    --workdir /opt/searxng-cache "$image" -m unittest discover -s tests -q \
    > "$release/check-searx-cache.log" 2>&1
echo "Caddy configuration, both MCP tool calls, and candidate SearXNG cache tests passed with /data detached"
